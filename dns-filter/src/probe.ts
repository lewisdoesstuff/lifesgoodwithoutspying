import { randomBytes } from 'crypto';
import { createSocket, RemoteInfo, Socket } from 'dgram';
import { readFileSync } from 'fs';
import { isIP } from 'net';
import { Blocklist, parseBlocklistDocument } from './blocklist';
import { allocBuffer } from './buffer';
import { Endpoint, parseEndpoint } from './config';
import { normalizeDomain, readDnsName, RCODE_NXDOMAIN } from './dns';

const CONTROL = 'example.com';
const MAX_RESOLVERS = 3;
const TIMEOUT_MS = 1000;
const A = 1;
const IN = 1;
const CNAME = 5;
const OPT = 41;

type Observation = 'usable A' | 'no usable A' | 'NXDOMAIN' | 'truncated response' |
  'malformed response' | 'timeout (no matching reply)' | 'socket error' | `RCODE ${number}`;

type PathResult = [Observation, Observation];

interface LiteralAddress {
  family: 4 | 6;
  key: string;
}

// Old Node cannot canonicalize IPv6 via URL or connect a UDP socket. Compare
// wire peers by expanded address, not spelling, and exclude mapped IPv4 (it
// would be misleading to label that traffic IPv6) and scoped IPv6 literals.
function literalAddress(host: string): LiteralAddress | null {
  const family = isIP(host);
  if (family === 4) {
    const first = Number(host.split('.')[0]);
    return first > 0 && first < 224 ? { family, key: host } : null;
  }
  if (family !== 6 || host.indexOf('%') !== -1) return null;

  let address = host.toLowerCase();
  if (address.indexOf('.') !== -1) {
    const end = address.lastIndexOf(':') + 1;
    const octets = address.slice(end).split('.').map(Number);
    address = address.slice(0, end) + ((octets[0] << 8) | octets[1]).toString(16) +
      ':' + ((octets[2] << 8) | octets[3]).toString(16);
  }
  const halves = address.split('::');
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves[1] ? halves[1].split(':') : [];
  const words = left.map((word) => parseInt(word, 16));
  while (words.length + right.length < 8) words.push(0);
  for (const word of right) words.push(parseInt(word, 16));
  if ((words[0] & 0xff00) === 0xff00 ||
      (words.slice(0, 5).every((word) => word === 0) && words[5] === 0xffff)) return null;
  const key = words.join(':');
  return key === '0:0:0:0:0:0:0:0' ? null : { family, key };
}

export function configuredResolvers(contents: string): { paths: Endpoint[]; skipped: number } {
  const paths: Endpoint[] = [];
  const seen = new Set<string>();
  let skipped = 0;
  for (const line of contents.split('\n')) {
    const fields = line.replace(/[#;].*$/, '').trim().split(/\s+/);
    if (fields[0] !== 'nameserver') continue;
    const address = fields.length === 2 ? literalAddress(fields[1]) : null;
    if (!address) {
      skipped += 1;
    } else if (!seen.has(address.key)) {
      seen.add(address.key);
      if (paths.length < MAX_RESOLVERS) paths.push({ host: fields[1], port: 53 });
      else skipped += 1;
    }
  }
  return { paths, skipped };
}

function queryFor(name: string, id: number): Buffer {
  const packet = allocBuffer(12 + name.length + 2 + 4);
  packet.writeUInt16BE(id, 0);
  packet.writeUInt16BE(0x0100, 2); // Recursion desired; same packet shape on every path.
  packet.writeUInt16BE(1, 4);
  let cursor = 12;
  for (const label of name.split('.')) {
    packet[cursor++] = label.length;
    packet.write(label, cursor, label.length, 'ascii');
    cursor += label.length;
  }
  cursor += 1; // Root terminator.
  packet.writeUInt16BE(A, cursor);
  packet.writeUInt16BE(IN, cursor + 2);
  return packet;
}

// A null result is not a reply to this query. Once the question matches,
// distinguish malformed, truncated and negative replies from usable data.
export function inspectProbeAnswer(packet: Buffer, id: number, name: string): Observation | null {
  if (packet.length < 12 || packet.readUInt16BE(0) !== id || packet.readUInt16BE(4) !== 1) return null;
  const flags = packet.readUInt16BE(2);
  if ((flags & 0xf800) !== 0x8000) return null; // QR set; standard opcode.
  const question = readDnsName(packet, 12);
  if (!question || question.name !== name || question.end + 4 > packet.length ||
      packet.readUInt16BE(question.end) !== A || packet.readUInt16BE(question.end + 2) !== IN) return null;
  if (flags & 0x0200) return 'truncated response';
  if (flags & 0x0040) return 'malformed response';

  const answerCount = packet.readUInt16BE(6);
  const authorityEnd = answerCount + packet.readUInt16BE(8);
  const recordCount = authorityEnd + packet.readUInt16BE(10);
  // An owner maps to an alias target or to whether its A records contain a
  // usable address. Only the answer section can satisfy the question.
  const answers = new Map<string, string | boolean>();
  let cursor = question.end + 4;
  let extendedRcode = -1;
  for (let index = 0; index < recordCount; index += 1) {
    const owner = packet[cursor] === 0 ? { name: '', end: cursor + 1 } : readDnsName(packet, cursor);
    if (!owner || owner.end + 10 > packet.length) return 'malformed response';
    const type = packet.readUInt16BE(owner.end);
    const recordClass = packet.readUInt16BE(owner.end + 2);
    const size = packet.readUInt16BE(owner.end + 8);
    const data = owner.end + 10;
    cursor = data + size;
    if (cursor > packet.length) return 'malformed response';

    if (type === A && recordClass === IN) {
      if (size !== 4 || !owner.name) return 'malformed response';
      if (index < answerCount) {
        const previous = answers.get(owner.name);
        if (typeof previous === 'string') return 'malformed response';
        const firstOctet = packet[data];
        answers.set(owner.name, previous === true || (firstOctet > 0 && firstOctet !== 127 && firstOctet < 224));
      }
    } else if (type === CNAME && recordClass === IN) {
      const target = readDnsName(packet, data);
      if (!owner.name || !target || target.end !== cursor) return 'malformed response';
      if (index < answerCount) {
        const previous = answers.get(owner.name);
        if (previous !== undefined && previous !== target.name) return 'malformed response';
        answers.set(owner.name, target.name);
      }
    } else if (type === OPT) {
      if (index < authorityEnd || owner.name || extendedRcode !== -1) return 'malformed response';
      extendedRcode = packet[owner.end + 4];
      for (let option = data; option < cursor;) {
        if (option + 4 > cursor) return 'malformed response';
        option += 4 + packet.readUInt16BE(option + 2);
        if (option > cursor) return 'malformed response';
      }
    }
  }
  if (cursor !== packet.length) return 'malformed response';

  let answer = answers.get(name);
  for (let hops = 0; typeof answer === 'string'; hops += 1) {
    if (hops >= answers.size) return 'malformed response'; // Cycle.
    answer = answers.get(answer);
  }
  const rcode = (Math.max(extendedRcode, 0) << 4) | (flags & 0x000f);
  if (rcode === RCODE_NXDOMAIN) return answer === undefined ? 'NXDOMAIN' : 'malformed response';
  if (rcode !== 0) return `RCODE ${rcode}`;
  return answer === true ? 'usable A' : 'no usable A';
}

export function samplePath(
  endpoint: Endpoint, names: [string, string], report: (result: PathResult) => void, timeoutMs = TIMEOUT_MS,
): void {
  const address = literalAddress(endpoint.host);
  if (!address) {
    report(['socket error', 'socket error']);
    return;
  }
  let socket: Socket;
  try {
    socket = createSocket(address.family === 4 ? 'udp4' : 'udp6');
  } catch {
    report(['socket error', 'socket error']);
    return;
  }
  const idBytes = randomBytes(4);
  const firstId = idBytes.readUInt16BE(0);
  const secondId = idBytes.readUInt16BE(2);
  const ids = [firstId, secondId === firstId ? (secondId + 1) & 0xffff : secondId];
  const results: [Observation?, Observation?] = [];
  let done = false;
  const finish = (missing: Observation) => {
    if (done) return;
    done = true;
    clearTimeout(timer);
    socket.close();
    report([results[0] || missing, results[1] || missing]);
  };
  const timer = setTimeout(() => finish('timeout (no matching reply)'), timeoutMs);
  const receive = (index: number, observation: Observation) => {
    if (done || results[index]) return;
    results[index] = observation;
    if (results[0] && results[1]) finish('socket error');
  };
  socket.on('error', () => finish('socket error'));
  socket.on('message', (packet: Buffer, peer: RemoteInfo) => {
    if (done || packet.length < 2 || peer.port !== endpoint.port) return;
    const index = ids.indexOf(packet.readUInt16BE(0));
    if (index === -1 || results[index]) return;
    const source = literalAddress(peer.address);
    if (!source || source.key !== address.key) return;
    const answer = inspectProbeAnswer(packet, ids[index], names[index]);
    if (answer !== null) receive(index, answer);
  });
  socket.bind(0, () => {
    for (let index = 0; !done && index < names.length; index += 1) {
      const query = queryFor(names[index], ids[index]);
      socket.send(query, 0, query.length, endpoint.port, endpoint.host, (error) => {
        if (error) receive(index, 'socket error');
      });
    }
  });
}

function isLoopback(host: string): boolean {
  const address = literalAddress(host);
  return address !== null && (address.family === 4 ? host.indexOf('127.') === 0 : address.key === '0:0:0:0:0:0:0:1');
}

function describePath(endpoint: Endpoint): string {
  return isIP(endpoint.host) === 6 ? `[${endpoint.host}]:${endpoint.port} (UDP A over IPv6)` :
    `${endpoint.host}:${endpoint.port} (UDP A over IPv4)`;
}

export function runDnsProbe(args: string[]): void {
  const skip = (reason: string) => console.log('not sampled: ' + reason);
  const [listener, generation, rules, artifact, resolvConf] = args;
  if (args.length !== 5 || !/^[A-Za-z0-9._-]+$/.test(generation) || generation === 'unknown' ||
      !/^[0-9]+$/.test(rules)) {
    skip('missing or invalid helper acknowledgement');
    return;
  }
  if (!/^(?:\[[^\]]+\]|[^:]+):[0-9]+$/.test(listener)) {
    skip('invalid helper listener');
    return;
  }
  let helper: Endpoint;
  try {
    helper = parseEndpoint(listener);
  } catch {
    skip('invalid helper listener');
    return;
  }
  if (!isLoopback(helper.host)) {
    skip('helper listener is not a literal loopback address');
    return;
  }
  let parsed;
  try {
    parsed = parseBlocklistDocument(readFileSync(artifact, 'utf8'));
  } catch {
    skip('domain artifact is unreadable or invalid');
    return;
  }
  const policy = new Blocklist(parsed.rules, parsed.metadata);
  if (policy.metadata.declaredRuleCount === null || policy.metadata.generation !== generation || policy.size !== Number(rules)) {
    skip('acknowledged generation does not match the domain artifact');
    return;
  }
  let listedName = '';
  for (const rule of parsed.rules) {
    const normalized = normalizeDomain(rule);
    if (normalized.length <= 253 && normalized.indexOf('.') > 0 && isIP(normalized) === 0) {
      listedName = normalized;
      break;
    }
  }
  if (!listedName || policy.isBlocked(CONTROL)) {
    skip('no usable exact listed sample and unblocked control');
    return;
  }
  let resolvers;
  try {
    resolvers = configuredResolvers(readFileSync(resolvConf, 'utf8'));
  } catch {
    skip('effective resolv.conf is unreadable');
    return;
  }
  console.log(`Samples: allowed ${CONTROL}; listed ${listedName}`);
  if (resolvers.paths.length === 0) console.log('Configured resolvers: no usable literal nameserver');
  if (resolvers.skipped) console.log(`Configured resolver entries not sampled: ${resolvers.skipped} (unsupported or over limit)`);

  const paths = [helper].concat(resolvers.paths);
  const results: PathResult[] = [];
  let pending = paths.length;
  const names: [string, string] = [CONTROL, listedName];
  paths.forEach((endpoint, index) => samplePath(endpoint, names, (result) => {
    results[index] = result;
    if (--pending !== 0) return;
    paths.forEach((path, position) => {
      const [allowed, denied] = results[position];
      const label = position === 0 ? 'Helper' : 'Configured resolver';
      const denial = denied === 'NXDOMAIN' ? 'NXDOMAIN (consistent with denial)' : denied;
      console.log(`${label} ${describePath(path)}: allowed=${allowed}; listed=${denial}`);
      if (position === 0) return;
      if (results[0][1] === 'NXDOMAIN' && denied === 'usable A') {
        console.log('  Listed sample was not denied on this path, unlike at the helper.');
      }
      if (results[0][0] === 'usable A' && allowed !== 'usable A') {
        console.log('  Allowed sample returned a usable A at the helper but not on this path.');
      }
    });
    console.log('UDP A samples only; NXDOMAIN does not identify which resolver denied the name.');
  }));
}
