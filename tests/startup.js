// Exercise the real startup handlers with a delayed status call and a minimal DOM.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const tick = () => new Promise(resolve => setImmediate(resolve));

function launch(snapshot) {
    const events = {}, nodes = {};
    function element() {
        return {
            addEventListener() {}, appendChild() {}, removeAttribute() {}, setAttribute() {},
            getAttribute() { return 'domains.sdp'; }, classList: { toggle() {} }
        };
    }
    const toggle = element();
    const document = {
        hidden: false, createElement: element, createTextNode: element,
        addEventListener(name, cb) { events[name] = cb; },
        getElementById(id) { return nodes[id] || (nodes[id] = element()); },
        querySelectorAll(sel) { return sel === '.item[data-key]' ? [toggle] : []; }
    };
    const tv = {
        calls: 0, roots: 0,
        luna: async () => ({}), appInfo: async () => ({}),
        hbc() { this.roots++; return Promise.resolve(); },
        ctl() {
            this.calls++;
            return new Promise((resolve, reject) => {
                this.finish = map => resolve({ stdoutString: map });
                this.fail = reject;
            });
        },
        parseStatus: map => map
    };
    const window = {
        localStorage: {
            getItem: () => snapshot, setItem(k, value) { snapshot = value; },
            removeItem() { snapshot = null; }
        },
        nospyTv: () => tv,
        nospyNav: () => ({ focus() {}, defaultFocus() {}, zoneOf: () => null }),
        nospyI18n: { t: key => key, setText(el, key) { el.textContent = key; } }
    };
    const context = vm.createContext({ document, window });
    for (const file of ['status', 'app'])
        vm.runInContext(fs.readFileSync('app/' + file + '.js', 'utf8'), context);
    return { tv, nodes, toggle, events, cache: () => snapshot };
}

(async () => {
    const live = { autostart: 'off', 'saved.domains.sdp': 'on' };
    const first = launch('bad JSON');
    assert.equal(first.nodes.verdict.textContent, 'verdict.checking');
    await tick();
    first.tv.finish(live);
    await tick();
    assert.deepStrictEqual(JSON.parse(first.cache()), live);

    const { tv, nodes, toggle, events, cache } = launch(first.cache());
    events.webOSRelaunch();
    events.visibilitychange();
    await tick();
    assert.equal(tv.roots, 1);
    assert.equal(tv.calls, 1);
    assert.equal(nodes.verdict.textContent, 'verdict.refreshing');
    assert.equal(nodes.status.hidden, false);
    assert(nodes['btn-main'].hidden && nodes['btn-purge'].disabled && toggle.disabled);
    tv.finish(live);
    await tick();
    assert.equal(nodes.verdict.textContent, 'verdict.off');
    assert(!toggle.disabled);
    events.visibilitychange();
    events.webOSRelaunch();
    await tick();
    assert.equal(tv.calls, 2);
    tv.finish(live);
    await tick();

    const failed = launch(cache());
    await tick();
    failed.tv.fail(new Error('offline'));
    await tick();
    assert.equal(failed.nodes.verdict.textContent, 'verdict.noAnswer');
    assert(failed.toggle.disabled);
    assert.equal(failed.cache(), null);
})().catch(e => { console.error(e); process.exitCode = 1; });
