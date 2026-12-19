const fs = require('node:fs');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const {jQueryFactory} = require('jquery/factory');
(async function () {
    const dom = new JSDOM('<!doctype html><html><body></body></html>', {runScripts: 'outside-only'});
    const w = dom.window, $ = jQueryFactory(w);
    w.$ = w.jQuery = $;
    w.eval(fs.readFileSync(require.resolve('knockout/build/output/knockout-latest.js'), 'utf8'));
    w.OCTOPRINT_VIEWMODELS = [];
    w.gettext = x => x;
    w.PNotify = function () {};
    $.fn.modal = function () { return this; };
    w.eval(fs.readFileSync('octoprint_rme_compatibility/static/js/rme_compatibility.js', 'utf8'));
    await new Promise(resolve => $(resolve));
    const ko = w.ko;
    const vm = new w.OCTOPRINT_VIEWMODELS[0].construct([{}, {}, {}, {}]);
    const sent = [];
    vm.command = (command, data) => { sent.push({command, data}); return $.Deferred().resolve().promise(); };
    const template = fs.readFileSync('octoprint_rme_compatibility/templates/rme_compatibility_tab.jinja2', 'utf8');
    const host = w.document.createElement('div');
    host.innerHTML = template.slice(template.indexOf('<p data-bind="visible: hasPreflight">'),
        template.indexOf('<p data-bind="visible: hasToolmapPrompt">'));
    w.document.body.append(host);
    ko.applyBindings(vm, host);
    const modal = $('#rme-print-check');
    const events = [];
    $.fn.modal = function (op) { if (this.is(modal)) events.push(op); return this; };
    const snapshot = (revision, stage, actions, id=42) => ({
        connected: true, supported: true, _snapshot: {epoch: 'preflight', revision},
        prompt: stage ? {kind:'preflight', preflight_id:id, stage, actions, message:'check ' + stage} : null
    });
    function apply(...args) { vm.acceptState(snapshot(...args)); ko.tasks.runEarly(); }
    const buttons = () => modal.find('.modal-footer button').toArray();
    const labels = () => buttons().map(b => b.textContent);
    apply(1, 'loading', []);
    assert.deepEqual(events, []);
    apply(2, 'warning', ['abort','print']);
    assert.equal(events.at(-1), 'show');
    assert.deepEqual(labels(), ['Cancel print', 'Print anyway']);
    assert.equal(modal.find('.modal-body p').first().text(), 'check warning');
    modal.modal('hide');
    apply(3, 'warning', ['abort','print']);
    assert.equal(events.at(-1), 'hide'); // Polls do not re-open a dismissed dialog.
    assert.equal(sent.length, 0);
    host.querySelector('p button').click();
    assert.equal(events.at(-1), 'show');
    buttons()[1].click();
    assert.deepEqual(JSON.parse(JSON.stringify(sent.pop())), {
        command: 'respond_preflight', data: {id:42, stage:'warning', action:'print'}
    });
    apply(4, 'bucket', ['empty','print','ignore']);
    assert.deepEqual(labels(), ['Empty bucket', 'Print with monitoring', 'Ignore for this print']);
    buttons()[0].click();
    assert.equal(sent.pop().data.action, 'empty');
    apply(5, 'parking', []);
    assert.deepEqual(labels(), []);
    apply(6, 'empty', ['done']);
    assert.deepEqual(labels(), ['Bucket emptied and installed']);
    apply(7, null); // The LCD answered first.
    assert.equal(events.at(-1), 'hide');
    assert.equal(sent.length, 0);
    apply(6, 'empty', ['done']);
    assert.equal(vm.hasPreflight(), false); // Late snapshots cannot resurrect the check.
    apply(8, 'mapped_fatal', ['abort'], 43);
    assert.deepEqual(labels(), ['Cancel print']);
    buttons()[0].click();
    assert.deepEqual(JSON.parse(JSON.stringify(sent.pop())), {
        command: 'respond_preflight', data: {id:43, stage:'mapped_fatal', action:'abort'}
    });
    apply(9, 'update', ['continue'], 44);
    assert.deepEqual(labels(), ['Continue']);
    dom.window.close();
})().catch(error => { console.error(error); process.exit(1); });
