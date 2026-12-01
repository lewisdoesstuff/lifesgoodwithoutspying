import { allocBuffer } from './buffer';

export interface DnsQuestion {
  name: string;
  end: number;
}

export const RCODE_SERVFAIL = 2;
export const RCODE_NXDOMAIN = 3;

export interface DnsQuery {
  id: number;
  flags: number;
  name: string;
  questionEnd: number;
  questionCount: number;
}

const MAX_DNS_NAME_LENGTH = 255;
const MAX_LABEL_LENGTH = 63;
const MAX_COMPRESSION_JUMPS = 32;

/**
 * Normalize a DNS name for blocklist comparisons. DNS names are treated as
 * ASCII (normally punycode) so that the same normalization works on old Node
 * runtimes without depending on Unicode or IDN APIs.
 */
export function normalizeDomain(value: string): string {
  let domain = value.trim().toLowerCase();

  while (domain.length > 0 && domain.charAt(domain.length - 1) === '.') {
    domain = domain.slice(0, -1);
  }

  if (domain.length === 0 || domain.length > MAX_DNS_NAME_LENGTH - 1) {
    return '';
  }

  const labels = domain.split('.');
  for (const label of labels) {
    if (
      label.length === 0 ||
      label.length > MAX_LABEL_LENGTH ||
      !/^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$/.test(label)
    ) {
      return '';
    }
  }

  return domain;
}

function isSafeLabel(label: string): boolean {
  return (
    label.length > 0 &&
    label.length <= MAX_LABEL_LENGTH &&
    /^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$/.test(label)
  );
}

/**
 * Read a possibly compressed DNS name. `end` points immediately after the
 * encoded name in the original message, which is what callers need when they
 * copy a question into a synthesized response.
 */
export function readDnsName(message: Buffer, offset: number): DnsQuestion | null {
  let cursor = offset;
  let encodedEnd = -1;
  let jumps = 0;
  let nameLength = 0;
  const labels: string[] = [];
  const visited: boolean[] = [];

  while (true) {
    if (cursor < 0 || cursor >= message.length) {
      return null;
    }

    const length = message[cursor];

    if ((length & 0xc0) === 0xc0) {
      if (cursor + 1 >= message.length) {
        return null;
      }

      if (encodedEnd < 0) {
        encodedEnd = cursor + 2;
      }

      const pointer = ((length & 0x3f) << 8) | message[cursor + 1];
      if (pointer >= cursor || pointer >= message.length || visited[pointer]) {
        return null;
      }

      jumps += 1;
      if (jumps > MAX_COMPRESSION_JUMPS) {
        return null;
      }

      visited[pointer] = true;
      cursor = pointer;
      continue;
    }

    if ((length & 0xc0) !== 0) {
      return null;
    }

    cursor += 1;
    if (length === 0) {
      if (encodedEnd < 0) {
        encodedEnd = cursor;
      }
      break;
    }

    if (length > MAX_LABEL_LENGTH || cursor + length > message.length) {
      return null;
    }

    nameLength += length + 1;
    if (nameLength > MAX_DNS_NAME_LENGTH - 1) {
      return null;
    }

    // 'ascii' masks the high bit on read, turning malformed labels into valid ones.
    const label = message.toString('binary', cursor, cursor + length).toLowerCase();
    if (!isSafeLabel(label)) {
      return null;
    }

    labels.push(label);
    cursor += length;
  }

  if (labels.length === 0) {
    return null;
  }

  return {
    name: labels.join('.'),
    end: encodedEnd,
  };
}

/**
 * Parse the first question in a conventional, uncompressed-or-compressed DNS
 * query. Queries with a non-zero QR bit, non-standard opcode, or a truncated
 * question are rejected. Multiple-question messages are retained so callers
 * can forward them, but cannot be answered by the simple NXDOMAIN synthesizer.
 */
export function parseDnsQuery(message: Buffer): DnsQuery | null {
  if (message.length < 12) {
    return null;
  }

  const flags = message.readUInt16BE(2);
  if ((flags & 0x8000) !== 0 || ((flags >> 11) & 0x0f) !== 0) {
    return null;
  }

  const questionCount = message.readUInt16BE(4);
  if (questionCount < 1) {
    return null;
  }

  const question = readDnsName(message, 12);
  if (question === null || question.end + 4 > message.length) {
    return null;
  }

  return {
    id: message.readUInt16BE(0),
    flags,
    name: question.name,
    questionEnd: question.end + 4,
    questionCount,
  };
}

/**
 * Build a minimal error response containing the original question. This
 * deliberately drops EDNS and additional sections rather than copying
 * attacker-controlled records into a response generated locally.
 */
export function makeErrorResponse(query: Buffer, parsed: DnsQuery, rcode: number): Buffer | null {
  if (parsed.questionCount !== 1 || parsed.questionEnd > query.length) {
    return null;
  }

  const questionLength = parsed.questionEnd - 12;
  const response = allocBuffer(12 + questionLength);
  query.copy(response, 0, 0, 2);

  // QR + the client's RD bit + the rcode. Other response bits are controlled
  // by this helper and are intentionally not echoed from the query.
  response.writeUInt16BE(0x8000 | (parsed.flags & 0x0100) | (rcode & 0x000f), 2);
  response.writeUInt16BE(1, 4);
  response.writeUInt16BE(0, 6);
  response.writeUInt16BE(0, 8);
  response.writeUInt16BE(0, 10);
  query.copy(response, 12, 12, parsed.questionEnd);

  return response;
}

// Preserve ordinary EDNS(0) negotiation for a single empty OPT request.
// Unknown, malformed, DNSSEC and option-bearing requests retain old behavior.
// In particular this does not implement COOKIE or authenticated DNS denial.
export function makeNxDomainResponse(query: Buffer, parsed: DnsQuery): Buffer | null {
  const response = makeErrorResponse(query, parsed, RCODE_NXDOMAIN);
  if (!response || parsed.questionCount !== 1 || query.length !== parsed.questionEnd + 11 ||
      query.readUInt16BE(6) !== 0 || query.readUInt16BE(8) !== 0 || query.readUInt16BE(10) !== 1) return response;
  const p = parsed.questionEnd;
  if (query[p] !== 0 || query.readUInt16BE(p + 1) !== 41 ||
      query.readUInt32BE(p + 5) !== 0 || query.readUInt16BE(p + 9) !== 0) return response;
  const result = allocBuffer(response.length + 11);
  response.copy(result, 0);
  // Fresh OPT, no request-supplied records or options. 1232 is a conservative
  // advertised UDP receive size, not a limit on TCP or evidence of TV behavior.
  result.writeUInt8(0, response.length);
  result.writeUInt16BE(41, response.length + 1);
  result.writeUInt16BE(1232, response.length + 3);
  result.writeUInt32BE(0, response.length + 5);
  result.writeUInt16BE(0, response.length + 9);
  result.writeUInt16BE(1, 10);
  return result;
}
