import { expect, it, spyOn } from 'bun:test';
import { createSocket, Socket } from 'dgram';
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';
import { parseDnsQuery } from '../src/dns';
import { configuredResolvers, inspectProbeAnswer, runDnsProbe, samplePath } from '../src/probe';

const CONTROL = 'example.com';
const LISTED = 'listed.example.test';
const ID = 0x1234;
const ASKER = Buffer.from([0xc0, 0x0c]);
const ADDRESS = Buffer.from([192, 0, 2, 1]);

function wireName(name: string): Buffer {
  const parts: Buffer[] = [];
  for (const label of name.split('.')) parts.push(Buffer.from([label.length]), Buffer.from(label, 'ascii'));
  return Buffer.concat(parts.concat(Buffer.from([0])));
}

function question(name: string): Buffer {
  const header = Buffer.alloc(12);
  header.writeUInt16BE(ID, 0);
  header.writeUInt16BE(0x0100, 2);
  header.writeUInt16BE(1, 4);
  return Buffer.concat([header, wireName(name), Buffer.from([0, 1, 0, 1])]);
}

function record(type: number, data: Buffer, owner = ASKER): Buffer {
  const header = Buffer.alloc(10);
  header.writeUInt16BE(type, 0);
  header.writeUInt16BE(1, 2);
  header.writeUInt16BE(data.length, 8);
  return Buffer.concat([owner, header, data]);
}

function reply(query: Buffer, flags: number, answers: Buffer[] = [], additional: Buffer[] = []): Buffer {
  const message = Buffer.from(query);
  message.writeUInt16BE(flags, 2);
  message.writeUInt16BE(answers.length, 6);
  message.writeUInt16BE(additional.length, 10);
  return Buffer.concat([message, ...answers, ...additional]);
}

function listen(host: string, port = 0): Promise<Socket> {
  return new Promise((resolve, reject) => {
    const socket = createSocket(host.indexOf(':') === -1 ? 'udp4' : 'udp6');
    socket.once('error', reject);
    socket.bind(port, host, () => resolve(socket));
  });
}

it('bounds literal configured paths, deduping IPv6 spelling without changing resolver order', () => {
  const result = configuredResolvers(`\n# example\n  nameserver 127.0.0.1 # local\n` +
    `nameserver 0:0:0:0:0:0:0:1\nnameserver ::1\nnameserver fe80::1%eth0\n` +
    `nameserver ::ffff:127.0.0.1\nnameserver localhost\nnameserver\n` +
    `nameserver 192.0.2.1 ; next\nnameserver 192.0.2.2\nnameserver 192.0.2.2\n`);
  expect(result).toEqual({ paths: [
    { host: '127.0.0.1', port: 53 }, { host: '0:0:0:0:0:0:0:1', port: 53 }, { host: '192.0.2.1', port: 53 },
  ], skipped: 5 });
});

it('requires a relevant non-sink A record, not NOERROR or an unrelated answer', () => {
  const query = question(CONTROL);
  const answer = record(1, ADDRESS);
  const unrelated = record(1, ADDRESS, wireName('unrelated.example.test'));
  expect(inspectProbeAnswer(reply(query, 0x8180, [answer]), ID, CONTROL)).toBe('usable A');
  for (const message of [reply(query, 0x8180), reply(query, 0x8180, [unrelated]),
    reply(query, 0x8180, [], [answer]), reply(query, 0x8180, [record(1, Buffer.alloc(4))]),
    reply(query, 0x8180, [record(1, Buffer.from([127, 0, 0, 1]))])]) {
    expect(inspectProbeAnswer(message, ID, CONTROL)).toBe('no usable A');
  }
});

it('requires a verified A for the alias target and does not treat the bare alias as resolution', () => {
  const query = question(CONTROL);
  const alias = wireName('control.example.test');
  const cname = record(5, alias);
  const answer = record(1, ADDRESS, alias);
  expect(inspectProbeAnswer(reply(query, 0x8180, [cname]), ID, CONTROL)).toBe('no usable A');
  expect(inspectProbeAnswer(reply(query, 0x8180, [answer, cname]), ID, CONTROL)).toBe('usable A');
  expect(inspectProbeAnswer(reply(query, 0x8180, [cname, record(5, ASKER, alias)]), ID, CONTROL)).toBe('malformed response');
});

it('distinguishes a good negative answer, another RCODE, truncation and malformed sections', () => {
  const query = question(CONTROL);
  const answer = record(1, ADDRESS);
  expect(inspectProbeAnswer(reply(query, 0x8183), ID, CONTROL)).toBe('NXDOMAIN');
  expect(inspectProbeAnswer(reply(query, 0x8185), ID, CONTROL)).toBe('RCODE 5');
  expect(inspectProbeAnswer(reply(query, 0x8383), ID, CONTROL)).toBe('truncated response');
  for (const message of [reply(query, 0x8183, [answer]), reply(query, 0x8180, [answer.slice(0, -1)]),
    reply(query, 0x8180, [record(1, Buffer.alloc(3))]), reply(query, 0x8180, [answer], [Buffer.from([0])])]) {
    expect(inspectProbeAnswer(message, ID, CONTROL)).toBe('malformed response');
  }
});

it('requires matching QR, opcode, ID, name, A and IN including unmasked wire bytes', () => {
  const query = question(CONTROL);
  const valid = reply(query, 0x8180, [record(1, ADDRESS)]);
  expect(inspectProbeAnswer(valid, ID + 1, CONTROL)).toBeNull();
  expect(inspectProbeAnswer(valid, ID, LISTED)).toBeNull();
  for (const flags of [0x0180, 0x8980]) expect(inspectProbeAnswer(reply(query, flags), ID, CONTROL)).toBeNull();
  for (const offset of [query.length - 3, query.length - 1, 13]) {
    const wrong = Buffer.from(valid);
    wrong[offset] |= 0x80;
    expect(inspectProbeAnswer(wrong, ID, CONTROL)).toBeNull();
  }
});

for (const [bindAddress, target] of [['127.0.0.1', '127.0.0.1'], ['::1', '0:0:0:0:0:0:0:1']]) {
  it(`observes the allowed and listed answers over loopback ${bindAddress}`, async () => {
    const socket = await listen(bindAddress);
    const seen: string[] = [];
    try {
      socket.on('message', (message, peer) => {
        const name = parseDnsQuery(message)!.name;
        seen.push(name);
        const response = name === CONTROL ? reply(message, 0x8180, [record(1, ADDRESS)]) : reply(message, 0x8183);
        socket.send(response, peer.port, peer.address);
      });
      const result = await new Promise((resolve) => samplePath({ host: target, port: socket.address().port },
        [CONTROL, LISTED], resolve, 500));
      expect(result).toEqual(['usable A', 'NXDOMAIN']);
      expect(seen.sort()).toEqual([CONTROL, LISTED].sort());
    } finally {
      socket.close();
    }
  });
}

it('ignores a matching packet from a different source address or port and does not retry', async () => {
  const correct = await listen('127.0.0.1');
  const port = correct.address().port;
  const wrongPort = await listen('127.0.0.1');
  const wrongAddress = await listen('127.0.0.2', port);
  let requests = 0;
  try {
    correct.on('message', (message, peer) => {
      requests += 1;
      if (parseDnsQuery(message)!.name === CONTROL) {
        wrongPort.send(reply(message, 0x8180, [record(1, ADDRESS)]), peer.port, peer.address);
      } else {
        wrongAddress.send(reply(message, 0x8183), peer.port, peer.address);
      }
    });
    const result = await new Promise((resolve) => samplePath({ host: '127.0.0.1', port }, [CONTROL, LISTED], resolve, 250));
    expect(result).toEqual(['timeout (no matching reply)', 'timeout (no matching reply)']);
    expect(requests).toBe(2);
  } finally {
    correct.close();
    wrongPort.close();
    wrongAddress.close();
  }
});

it('reports a nonliteral path as unavailable instead of using hostname lookup', async () => {
  const result = await new Promise((resolve) => samplePath({ host: 'localhost', port: 53 }, [CONTROL, LISTED], resolve));
  expect(result).toEqual(['socket error', 'socket error']);
});

it('does not sample an unreadable resolver file, missing sample or control listed by policy', () => {
  const directory = mkdtempSync(join(tmpdir(), 'nospy-probe-'));
  const artifact = join(directory, 'domains');
  const resolvConf = join(directory, 'resolv.conf');
  const log = spyOn(console, 'log').mockImplementation(() => {});
  try {
    const fixtures = [
      { rules: [LISTED], reason: 'effective resolv.conf is unreadable' },
      { rules: [], reason: 'no usable exact listed sample and unblocked control' },
      { rules: ['*.example.test'], reason: 'no usable exact listed sample and unblocked control' },
      { rules: [CONTROL, LISTED], reason: 'no usable exact listed sample and unblocked control' },
    ];
    for (const { rules, reason } of fixtures) {
      writeFileSync(artifact, `# lifesgoodwithoutspying dns-filter generation probe-test rules ${rules.length}\n${rules.join('\n')}\n`);
      log.mockClear();
      runDnsProbe(['127.0.0.1:5321', 'probe-test', String(rules.length), artifact, resolvConf]);
      expect(log.mock.calls).toEqual([['not sampled: ' + reason]]);
    }
    for (const badListener of ['127.0.0.1', '127.0.0.1:0', '127.0.0.256:5354', '192.0.2.1:5354']) {
      log.mockClear();
      runDnsProbe([badListener, 'probe-test', '1', artifact, resolvConf]);
      expect(log.mock.calls.length).toBe(1);
      expect(log.mock.calls[0][0]).toMatch(/^not sampled: (invalid helper listener|helper listener is not a literal loopback address)$/);
    }
  } finally {
    log.mockRestore();
    unlinkSync(artifact);
    rmdirSync(directory);
  }
});
