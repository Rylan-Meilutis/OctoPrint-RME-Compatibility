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
    host.innerHTML = template.slice(template.indexOf('<p data-bind="visible: bucketSummary'),
        template.indexOf('<p>Live printer state.'));
    w.document.body.append(host);
    ko.applyBindings(vm, host);
    let revision=0;
    function update(tune) {
        vm.acceptState({connected:true, supported:true, machine:{tune:1}, lock:{locked:false},
            _snapshot:{epoch:'xl-controls',revision:++revision},tune:{updated:Date.now()/1000,...tune}});
        vm.tick(Date.now());
        ko.tasks.runEarly();
    }
    update({});
    assert.equal(host.querySelectorAll('input').length, 0);
    assert.equal(vm.heaterStatus(), '');
    update({bucket_tenths:122, bucket_capacity:2000, bucket_threshold:1800});
    assert.match(host.textContent, /12\.2 \/ 2000.*1800/);
    update({chamber_heater:1,chamber_limit:60,enclosure_min_pwm:128,heater_fan_pwm:-1});
    assert.match(host.textContent, /60 °C/);
    assert.match(host.textContent, /Enclosure fan minimum: 50%/);
    assert.match(host.textContent, /Active Heater fans: Auto/);
    const inputs = host.querySelectorAll('input');
    assert.equal(inputs.length, 2);
    inputs[0].value = '42';
    inputs[0].dispatchEvent(new w.Event('change'));
    ko.tasks.runEarly();
    host.querySelector('button').click();
    assert.deepEqual(JSON.parse(JSON.stringify(sent.pop())), {
        command:'set_print_override',data:{kind:'enclosure_min_pwm',value:42}
    });
    update({chamber_heater:1,heater_held:1,heater_fault:1,enclosure_min_pwm:-2,heater_fan_pwm:44});
    assert.match(host.textContent, /Active Heater fault/);
    assert.equal(host.querySelectorAll('input').length, 1);
    assert.equal(host.querySelector('input').disabled, true);
    host.querySelectorAll('button')[1].click();
    assert.equal(sent.pop().data.value, 'auto');
    update({chamber_heater:0,heater_fan_pwm:-2,enclosure_min_pwm:-2});
    assert.equal(host.querySelectorAll('input').length, 0);
    assert.equal(vm.bucketSummary(), '');
    dom.window.close();
})().catch(error => { console.error(error); process.exit(1); });
