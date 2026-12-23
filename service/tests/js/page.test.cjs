// SPDX-License-Identifier: GPL-3.0-or-later
// The settings page (frontends/web/app.js) with Konfusion's kit, on a small fake DOM and a
// pretended Konfusion.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const nodeTest = require('node:test');
const {fakeDocument} = require('./fake-dom.cjs');

const WEB = path.join(__dirname, '..', '..', '..', 'frontends', 'web');
const APP = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const KIT = fs.readFileSync(path.join(__dirname, 'konfusion-kit.cjs'), 'utf8');
const SCHEMA = JSON.parse(fs.readFileSync(path.join(WEB, 'settings-schema.json'), 'utf8')).keys;
const DEFAULTS = Object.fromEntries(Object.entries(SCHEMA).map(([key, s]) => [key, s.default]));

// Each must end by itself, for whoever runs them.
const test = (name, run) => nodeTest(name, {timeout: 10000}, run);

const settle = async () => {
    for (let i = 0; i < 20; i++)
        await new Promise(done => setImmediate(done));
};
const copy = value => JSON.parse(JSON.stringify(value));

const CASE = {
    name: 'HP Omen 30L', label: 'Case', modes: ['Static', 'Breathing', 'Rainbow'],
    default_mode: 'Static', colourless_modes: ['Rainbow'], speed_modes: ['Breathing', 'Rainbow'],
    range_modes: ['Breathing'], zones: ['Logo', 'Fan'], zone_labels: ['Front logo', 'Top fan'],
};
const PC = {id: 'OMEN-PC', label: 'OMEN-PC', 'has-lcd': true, connected: true, lcd: true,
    case: true, ram: true, error: '', lights: [CASE]};
const KEYBOARD = {id: 'IQUNIX-KEYBOARD', label: 'IQUNIX-KEYBOARD', 'has-lcd': false,
    connected: true, lights: [{name: 'MG65', modes: ['Static'], zones: ['Keys']}]};
const STATUS = {auto: {app: '', colour: ''}, 'has-default': true, devices: [PC, KEYBOARD]};

function run(source, globals) {
    const module = {exports: {}};
    const all = {...globals, module};
    new Function(...Object.keys(all), source)(...Object.values(all));
    return module.exports;
}

/** The page, connected to a pretended Konfusion that keeps `settings` and `status`. */
async function open({settings = {}, status = STATUS, tool = 'running', connect} = {}) {
    const document = fakeDocument();
    const main = document.createElement('main');
    main.setAttribute('id', 'page');
    document.body.append(main);
    const urls = {made: [], revoked: []};
    const URL = {
        createObjectURL: blob => (urls.made.push(blob), `blob:${blob}`),
        revokeObjectURL: url => urls.revoked.push(url),
    };
    const listeners = {};
    const calls = [];
    const k = {
        document, urls, calls,
        settings: {...copy(DEFAULTS), ...copy(settings)},
        status: copy(status),
        tool: {status: tool},
        hold: null, // a promise every save waits for
        refuse: null, // what every save is refused with
        gone: [], // pictures Konfusion can't show
        save(change) {
            calls.push(change);
            return Promise.resolve(k.hold).then(() => {
                if (k.refuse)
                    throw new Error(k.refuse);
                for (const [key, value] of Object.entries(change.set ?? {}))
                    k.settings[key] = value;
                if (change.merge)
                    k.settings[change.merge] = {...k.settings[change.merge], ...change.entries};
                return copy(k.settings);
            });
        },
        async live(more = {}) {
            listeners.live({tool: k.tool, settings: copy(k.settings), settings_error: '',
                status: copy(k.status), status_error: '', ...more});
            await settle();
        },
        async connection(online) {
            listeners.connection(online);
            await settle();
        },
    };
    const client = {
        settings: {
            get: async () => copy(k.settings),
            set: changes => k.save({set: copy(changes)}),
            merge: (key, entries) => k.save({merge: key, entries: copy(entries)}),
        },
        onLive: cb => (listeners.live = cb),
        onConnection: cb => (listeners.connection = cb),
        files: {
            put: async file => (calls.push({put: file.name}), `/pictures/${file.name}`),
            blob: async p => {
                calls.push({blob: p});
                if (k.gone.includes(p))
                    throw new Error('no such picture');
                return p;
            },
        },
    };
    let ids = 0;
    k.timers = new Map(); // the page's still going: id -> {run, ms}
    const timers = {
        setTimeout: (run, ms) => (k.timers.set(++ids, {run, ms}), ids),
        clearTimeout: id => k.timers.delete(id),
    };
    /** Let every timer of at most `ms` go off. */
    k.pass = async ms => {
        for (const [id, timer] of [...k.timers]) {
            if (timer.ms <= ms && k.timers.delete(id))
                timer.run();
        }
        await settle();
    };
    // The kit's own ones only make its "Saved" go away again.
    const Kit = run(KIT, {document, URL, setTimeout: () => 1, clearTimeout() {}});
    run(APP, {document, Kit, URL, Konfusion: {connect: connect ?? (async () => client)}, ...timers});
    await settle();
    if (listeners.live)
        await k.live();

    k.saves = () => calls.filter(call => call.set || call.merge);
    k.inputs = () => document.querySelectorAll('input, select, button')
        .filter(el => el.getAttribute('role') !== 'tab');
    k.tabs = () => document.querySelectorAll('.tab');
    k.panel = label => document.querySelectorAll('div').find(el =>
        el.getAttribute('aria-labelledby') === k.tabs().find(t => t.textContent === label)?.id);
    k.headline = () => document.querySelector('.status-line').textContent;
    /** The row with this title on a tab: its element. */
    k.row = (tab, title, nth = 0) => k.panel(tab).querySelectorAll('.field').filter(el =>
        el.querySelector('.field-label').children[0].textContent === title)[nth];
    k.input = (...where) => k.row(...where).querySelector('input, select, button');
    k.change = async (where, value) => {
        const input = k.input(...where);
        if (typeof value === 'boolean')
            input.checked = value;
        else
            input.value = String(value);
        input.say('change');
        await settle();
    };
    return k;
}

test('test_set_setting_sends_set_and_merge_for_tables', async () => {
    const k = await open();
    await k.change(['OMEN-PC', 'Screen on'], false);
    await k.change(['OMEN-PC', 'Fit'], 1);
    await k.change(['OMEN-PC', 'Lights on'], false);
    await k.change(['OMEN-PC', 'Front logo'], '#dc8add');
    await k.change(['OMEN-PC', 'All'], '#00ff00');
    await k.change(['Auto', 'Auto mode'], true);
    await k.change(['Auto', 'IQUNIX-KEYBOARD'], false);
    assert.deepEqual(k.saves(), [
        {set: {'lcd-enabled': false}},
        {set: {'lcd-fit': 'fit'}},
        {merge: 'device-enabled', entries: {'OMEN-PC': false}},
        {merge: 'zone-colours', entries: {'HP Omen 30L/Logo': '#DC8ADD'}},
        {merge: 'zone-colours',
            entries: {'HP Omen 30L/Logo': '#00FF00', 'HP Omen 30L/Fan': '#00FF00'}},
        {merge: 'auto-devices', entries: {'OMEN-PC': true, 'IQUNIX-KEYBOARD': true}},
        {merge: 'auto-devices', entries: {'IQUNIX-KEYBOARD': false}},
    ]);
    // Every control that shows a setting follows it.
    assert.equal(k.input('OMEN-PC', 'Top fan').value, '#00ff00');
    assert.equal(k.input('Auto', 'Auto mode').checked, false);
});

test('test_page_disables_when_hub_offline', async () => {
    const k = await open();
    assert.equal(k.headline(), 'RGB Hub is running');
    assert.ok(k.inputs().some(el => !el.disabled));
    const lights = k.input('OMEN-PC', 'Front logo');

    const stops = [
        ['RGB Hub is not running', () => k.live({tool: {status: 'stopped'}, status: {}})],
        ['RGB Hub is not running', () => k.live({tool: null, status: null})],
        // Konfusion has started it, but it has not looked for its devices yet.
        ['RGB Hub is starting…', () => k.live({status: {}})],
        ['RGB Hub is starting…', () => k.live({tool: {status: 'ok'}, status: null})], // no file yet
        // Ended the hard way: the report it left behind says nothing about now.
        ['RGB Hub is not running', () => k.live({tool: {status: 'failing'}})],
        ['RGB Hub is not running', () => k.live({tool: {status: 'off'}})],
        ['RGB Hub’s status can’t be read: half written',
            () => k.live({status: null, status_error: 'half written'})],
        ['Your settings can’t be read: a typo',
            () => k.live({settings: null, settings_error: 'a typo'})],
        ['Konfusion is not answering', () => k.connection(false)],
    ];
    for (const [words, stop] of stops) {
        await stop();
        assert.equal(k.headline(), words);
        assert.deepEqual(k.inputs().filter(el => !el.disabled && !el.hidden), [], words);
        // What was there stays, and a colour dialog that was still open changes nothing.
        assert.equal(k.input('OMEN-PC', 'Front logo'), lights);
        await k.change(['OMEN-PC', 'Front logo'], '#123456');
        assert.deepEqual(k.saves(), [], words);
        assert.equal(lights.value, '#ffffff', words);

        await k.connection(true);
        await k.live();
        assert.equal(k.headline(), 'RGB Hub is running');
        assert.equal(lights.disabled, false);
    }
});

test('test_a_change_that_waited_is_not_sent_once_the_hub_stopped', async () => {
    const k = await open();
    let go;
    k.hold = new Promise(done => (go = done));
    await k.change(['OMEN-PC', 'Front logo'], '#111111');
    await k.change(['OMEN-PC', 'Front logo'], '#222222');
    await k.live({tool: {status: 'stopped'}, status: {}});
    go();
    await settle();
    assert.equal(k.saves().length, 1);
    assert.match(k.row('OMEN-PC', 'Front logo').textContent, /RGB Hub is not running/);
    assert.equal(k.input('OMEN-PC', 'Front logo').value, '#111111');
});

test('test_many_changes_are_sent_as_few_saves', async () => {
    const k = await open();
    let go;
    k.hold = new Promise(done => (go = done));
    for (let level = 1; level <= 60; level++) {
        await k.change(['OMEN-PC', 'Brightness', 0], level);
        await k.change(['OMEN-PC', 'Front logo'], `#0000${level + 10}`);
        await k.change(['OMEN-PC', 'Top fan'], `#0000${level + 10}`);
    }
    go();
    await settle();
    assert.deepEqual(k.saves(), [
        {set: {'lcd-brightness': 1}},
        {merge: 'zone-colours', entries: {'HP Omen 30L/Logo': '#000011'}},
        {set: {'lcd-brightness': 60}},
        {merge: 'zone-colours',
            entries: {'HP Omen 30L/Logo': '#000070', 'HP Omen 30L/Fan': '#000070'}},
    ]);
    assert.equal(k.input('OMEN-PC', 'Brightness', 0).value, '60');
});

test('test_refused_save_is_said_and_the_saved_value_comes_back', async () => {
    const k = await open({settings: {'lcd-brightness': 40}});
    k.refuse = 'could not save: the disk is full';
    await k.change(['OMEN-PC', 'Brightness', 0], 70);
    const row = k.row('OMEN-PC', 'Brightness', 0);
    assert.match(row.querySelector('.error').textContent, /the disk is full/);
    assert.equal(k.input('OMEN-PC', 'Brightness', 0).value, '40');
});

test('test_recent_images_pushed_on_upload', async () => {
    const k = await open({settings: {'lcd-image': '/a.png', 'lcd-recent-images': ['/a.png', '/b.png']}});
    k.settings['lcd-recent-images'] = ['/c.png', '/a.png', '/b.png']; // another window's, just now
    const file = k.panel('OMEN-PC').querySelectorAll('input').find(el => el.type === 'file');
    const upload = async chosen => {
        file.files = [chosen];
        file.say('change');
        await settle();
    };
    await upload({name: 'cat.png', size: 1000});
    assert.deepEqual(k.calls.filter(call => call.put), [{put: 'cat.png'}]);
    assert.deepEqual(k.saves(), [
        {set: {'lcd-recent-images': ['/pictures/cat.png', '/c.png', '/a.png', '/b.png']}},
        {set: {'lcd-image': '/pictures/cat.png'}},
    ]);
    // One used before only becomes the picture; the row of them keeps its order.
    const strip = k.document.querySelector('.picture-recent');
    strip.children[1].click();
    await settle();
    assert.deepEqual(k.saves().at(-1), {set: {'lcd-image': '/c.png'}});

    const before = k.calls.length;
    await upload({name: 'big.png', size: 20 * 1024 * 1024 + 1});
    assert.match(k.document.querySelector('.picture').textContent,
        /Could not use big\.png: it is larger than 20 MB/);
    await upload({name: 'none.png', size: 0});
    assert.match(k.document.querySelector('.picture').textContent, /none\.png: the file is empty/);
    assert.equal(k.calls.length, before);
});

test('test_pictures_shown_freed_and_left_out_when_gone', async () => {
    const k = await open({settings: {'lcd-image': '/a.png', 'lcd-recent-images': ['/a.png', '/b.png', '/c.png']}});
    assert.deepEqual(k.urls.made.sort(), ['/a.png', '/b.png', '/c.png']);
    k.settings['lcd-recent-images'] = ['/a.png', '/b.png'];
    await k.live();
    assert.deepEqual(k.urls.revoked, ['blob:/c.png']);
    k.gone = ['/gone.png'];
    k.settings['lcd-recent-images'] = ['/gone.png', '/a.png', '/b.png'];
    await k.live();
    assert.equal(k.document.querySelector('.picture-recent').children.length, 2);
    await k.live();
    assert.equal(k.calls.filter(call => call.blob === '/gone.png').length, 1);
});

test('test_pictures_that_come_back_are_shown_again', async () => {
    const k = await open({settings: {'lcd-image': '/a.png', 'lcd-recent-images': ['/a.png', '/b.png', '/c.png']}});
    const strip = () => k.document.querySelector('.picture-recent').children.length;
    const asked = () => k.calls.filter(call => call.blob === '/late.png').length;
    k.gone = ['/late.png'];
    k.settings['lcd-recent-images'] = ['/late.png', '/a.png', '/b.png'];
    await k.live();
    assert.equal(strip(), 2);
    k.gone = [];
    const before = asked();
    k.status.auto = {app: 'firefox.desktop', colour: ''};
    await k.live(); // only the report changed
    assert.equal(asked(), before);
    k.settings['lcd-brightness'] = 11;
    await k.live();
    assert.equal(strip(), 3);

    // The hub is back.
    k.gone = ['/late2.png'];
    k.settings['lcd-recent-images'] = ['/late2.png', '/a.png', '/b.png'];
    await k.live();
    assert.equal(strip(), 2);
    k.gone = [];
    await k.live({status: {}});
    await k.live();
    assert.equal(strip(), 3);
});

test('test_owner_is_told_when_the_chosen_picture_cannot_be_shown', async () => {
    const k = await open({settings: {'lcd-image': '/a.png', 'lcd-recent-images': ['/a.png']}});
    const told = () => k.panel('OMEN-PC').querySelectorAll('.banner')
        .filter(el => !el.hidden && /image can’t be shown/.test(el.textContent)).length;
    assert.equal(told(), 0);
    k.gone = ['/big.png'];
    k.settings['lcd-image'] = '/big.png';
    await k.live();
    assert.equal(told(), 1);
    // Asked for once, and not again and again by the page's own updates.
    const asked = () => k.calls.filter(call => call.blob === '/big.png').length;
    assert.equal(asked(), 1);
    k.status.auto = {app: 'firefox.desktop', colour: ''};
    await k.live();
    assert.equal(asked(), 1);
    k.settings['lcd-brightness'] = 5;
    await k.live();
    assert.equal(asked(), 2);
    k.settings['lcd-image'] = '';
    await k.live();
    assert.equal(told(), 0);
    k.settings['lcd-image'] = '/big.png';
    await k.live();
    assert.equal(told(), 1);
    k.gone = [];
    k.settings['lcd-brightness'] = 12;
    await k.live();
    assert.equal(told(), 0);
});

test('test_focus_and_changes_stay_when_other_lights_come_and_go', async () => {
    const k = await open();
    const RAM = {name: 'ENE DRAM', label: 'RAM', modes: ['Static'], zones: ['Stick']};
    k.tabs()[1].click();
    const logo = k.input('OMEN-PC', 'Front logo');
    logo.focus();
    logo.value = '#0000aa'; // chosen in the dialog, not yet closed
    const same = async words => {
        await k.live();
        assert.equal(k.input('OMEN-PC', 'Front logo'), logo, words);
        assert.equal(k.document.activeElement, logo, words);
        assert.equal(logo.value, '#0000aa', words);
    };
    await same('nothing new');
    k.settings['lcd-brightness'] = 33;
    k.status.auto = {app: 'firefox.desktop', colour: '#ff8000'};
    await same('another setting and the app');
    k.status.devices[0].lights = [CASE, RAM];
    await same('RAM after it');
    const stick = k.input('OMEN-PC', 'Stick');
    assert.ok(stick);
    k.status.devices[0].lights = [RAM, RAM, CASE]; // two sticks of one name, before it
    await same('RAM before it');
    assert.equal(k.input('OMEN-PC', 'Stick'), stick);
    assert.deepEqual(k.panel('OMEN-PC').querySelectorAll('h2').map(el => el.textContent).slice(-3),
        ['RAM', 'RAM', 'Case']);
    k.status.devices[0].lights = [CASE, RAM];
    await same('the other way round');
    k.status.devices[0].lights = [CASE];
    await same('RAM gone');
    assert.equal(k.row('OMEN-PC', 'Stick'), undefined);
    logo.say('change');
    await settle();
    assert.deepEqual(k.saves(), [{merge: 'zone-colours', entries: {'HP Omen 30L/Logo': '#0000AA'}}]);
});

test('test_tabs_rebuilt_only_when_devices_change', async () => {
    const k = await open();
    assert.deepEqual(k.tabs().map(t => t.textContent), ['Auto', 'OMEN-PC', 'IQUNIX-KEYBOARD']);
    k.tabs()[1].click();
    const [tab, lights, picture] =
        [k.tabs()[1], k.input('OMEN-PC', 'Front logo'), k.document.querySelector('.picture')];
    k.status.auto = {app: 'firefox.desktop', colour: '#ff8000'};
    await k.live();
    await k.live({status: {}});
    await k.live();
    assert.equal(k.tabs()[1], tab);
    assert.equal(k.input('OMEN-PC', 'Front logo'), lights);

    // Its lights went away: only they do; then they are back.
    k.status.devices[0].lights = [];
    k.status.devices[0].case = false;
    await k.live();
    assert.equal(k.tabs()[1], tab);
    assert.equal(k.row('OMEN-PC', 'Front logo'), undefined);
    assert.equal(k.document.querySelector('.picture'), picture);
    assert.match(k.panel('OMEN-PC').textContent, /The case lights cannot be reached/);
    k.status = copy(STATUS);
    await k.live();
    assert.ok(k.row('OMEN-PC', 'Front logo'));

    // The device whose tab is open is gone.
    k.status.devices = [KEYBOARD];
    await k.live();
    assert.deepEqual(k.tabs().map(t => t.textContent), ['Auto', 'IQUNIX-KEYBOARD']);
    assert.equal(k.tabs()[0].getAttribute('aria-selected'), 'true');
    assert.equal(k.row('Auto', 'OMEN-PC'), undefined);
});

test('test_auto_mode_says_what_this_window_shows', async () => {
    const k = await open();
    assert.match(k.panel('Auto').textContent,
        /Your normal settings show while this window has focus\./);
});

test('test_no_devices_and_a_hub_that_never_ran', async () => {
    const none = await open({status: {...STATUS, devices: []}});
    assert.deepEqual(none.tabs().map(t => t.textContent), ['Auto']);
    assert.equal(none.headline(), 'RGB Hub found no devices');
    assert.equal(none.input('Auto', 'Auto mode').checked, false);
    assert.equal(none.input('Auto', 'Auto mode').disabled, true);

    const never = await open({status: null, tool: 'idle'});
    assert.deepEqual(never.tabs().map(t => t.textContent), ['Auto', 'OMEN-PC', 'IQUNIX-KEYBOARD']);
    assert.equal(never.headline(), 'RGB Hub is not running');
});

test('test_default_buttons_need_running_hub', async () => {
    const k = await open({status: {...STATUS, 'has-default': false}});
    const [save, load] = ['Save current look as Default', 'Go back to the Default']
        .map(title => k.input('Auto', title));
    assert.deepEqual([save.disabled, load.disabled], [false, true]);
    await k.live({status: {}});
    assert.deepEqual([save.disabled, load.disabled], [true, true]);
    assert.match(k.row('Auto', 'Save current look as Default').textContent, /Needs RGB Hub running/);
    await k.live();

    save.click();
    save.click();
    await settle();
    assert.deepEqual(k.saves(), [{set: {'default-action': 'save'}}]);
    assert.deepEqual([save.disabled, load.disabled], [true, true]); // until the hub has done it
    k.settings['default-action'] = '';
    k.status['has-default'] = true;
    await k.live();
    assert.deepEqual([save.disabled, load.disabled], [false, false]);
    assert.match(k.row('Auto', 'Save current look as Default').textContent, /Saved as the Default/);
    load.click();
    await settle();
    assert.deepEqual(k.saves().at(-1), {set: {'default-action': 'load'}});
});

/** The page with a save on its way, one waiting, and then a click on Save or Load. */
async function clickWhileSaving(title) {
    const k = await open();
    let go;
    k.hold = new Promise(done => (go = done));
    await k.change(['OMEN-PC', 'Brightness', 0], 10);
    await k.change(['OMEN-PC', 'Brightness', 0], 20);
    await k.change(['OMEN-PC', 'Front logo'], '#111111');
    k.input('Auto', title).click();
    await settle();
    return {k, go};
}

for (const [title, action] of [['Save current look as Default', 'save'], ['Go back to the Default', 'load']]) {
    test(`test_${action}_comes_after_every_change_made_before_it`, async () => {
        const {k, go} = await clickWhileSaving(title);
        assert.equal(k.saves().length, 2); // the third waits, and so does the request
        go();
        await settle();
        assert.deepEqual(k.saves(), [
            {set: {'lcd-brightness': 10}},
            {merge: 'zone-colours', entries: {'HP Omen 30L/Logo': '#111111'}},
            {set: {'lcd-brightness': 20}},
            {set: {'default-action': action}},
        ]);
    });

    test(`test_${action}_is_not_sent_when_a_change_before_it_failed`, async () => {
        const {k, go} = await clickWhileSaving(title);
        k.refuse = 'the disk is full';
        go();
        await settle();
        assert.equal(k.saves().some(call => call.set?.['default-action']), false);
        assert.match(k.row('Auto', title).textContent,
            /A change made just before could not be saved/);
        assert.equal(k.headline(), 'RGB Hub is running');
        // The owner has been told: asking again works.
        k.refuse = null;
        k.input('Auto', title).click();
        await settle();
        assert.deepEqual(k.saves().at(-1), {set: {'default-action': action}});
    });

    test(`test_a_change_during_${action}_is_refused_in_words`, async () => {
        const {k, go} = await clickWhileSaving(title);
        const during = async () => {
            assert.equal(k.headline(), 'RGB Hub is working on the Default look…');
            assert.deepEqual(k.inputs().filter(el => !el.disabled && !el.hidden), []);
            const before = k.saves().length;
            // A slider still held, or a colour dialog still open.
            await k.change(['OMEN-PC', 'Top fan'], '#222222');
            assert.equal(k.saves().length, before);
            assert.match(k.row('OMEN-PC', 'Top fan').textContent, /working on the Default look/);
            assert.equal(k.input('OMEN-PC', 'Top fan').value, '#ffffff');
        };
        await during(); // while it waits for the changes before it
        go();
        await settle();
        await during(); // while the hub works on it
        k.settings['default-action'] = '';
        await k.live();
        assert.equal(k.headline(), 'RGB Hub is running');
        await k.change(['OMEN-PC', 'Top fan'], '#222222');
        assert.deepEqual(k.saves().at(-1),
            {merge: 'zone-colours', entries: {'HP Omen 30L/Fan': '#222222'}});
    });
}

test('test_an_old_failure_does_not_stop_save', async () => {
    const k = await open();
    k.refuse = 'the disk is full';
    await k.change(['OMEN-PC', 'Brightness', 0], 10);
    k.refuse = null;
    k.input('Auto', 'Save current look as Default').click();
    await settle();
    assert.deepEqual(k.saves().at(-1), {set: {'default-action': 'save'}});
});

test('test_another_windows_request_holds_changes_back_too', async () => {
    const k = await open({settings: {'default-action': 'load'}});
    assert.equal(k.headline(), 'RGB Hub is working on the Default look…');
    assert.deepEqual(k.inputs().filter(el => !el.disabled && !el.hidden), []);
});

const TITLES = {save: 'Save current look as Default', load: 'Go back to the Default'};
const LOOK = {'lcd-brightness': 70, 'device-brightness': {b: 1, a: 2}};

/** The page after Save or Load was pressed and the hub said nothing for 15 seconds. */
async function unanswered(action, {settings = {}, refuse = null, before = () => {}} = {}) {
    const k = await open({settings: {'default-look': JSON.stringify(LOOK), ...settings}});
    k.input('Auto', TITLES[action]).click();
    await settle();
    await k.pass(14999);
    assert.equal(k.headline(), 'RGB Hub is working on the Default look…');
    await before(k);
    k.refuse = refuse;
    await k.pass(15000);
    k.refuse = null;
    k.note = () => k.row('Auto', TITLES[action]).textContent;
    return k;
}

for (const action of ['save', 'load']) {
    test(`test_${action}_without_an_answer_unlocks_the_page_and_is_taken_back`, async () => {
        const k = await unanswered(action);
        // So that a hub that wakes up later doesn't do it over what is changed from now on.
        assert.deepEqual(k.saves(), [{set: {'default-action': action}}, {set: {'default-action': ''}}]);
        assert.match(k.note(), /RGB Hub didn’t answer, so the request was taken back/);
        assert.match(k.headline(), /RGB Hub didn’t answer/);
        await k.change(['OMEN-PC', 'Brightness', 0], 20);
        assert.deepEqual(k.saves().at(-1), {set: {'lcd-brightness': 20}});
        // Not at once: the hub must see that it was taken back, or a new one looks like the old.
        assert.equal(k.input('Auto', TITLES[action]).disabled, true);
        await k.pass(3000);
        assert.equal(k.input('Auto', TITLES[action]).disabled, false);
        assert.equal(k.timers.size, 0);
        k.input('Auto', TITLES[action]).click();
        await settle();
        assert.equal(k.headline(), 'RGB Hub is working on the Default look…');
        k.settings['default-action'] = '';
        await k.live();
        assert.equal(k.headline(), 'RGB Hub is running');
        assert.equal(k.timers.size, 0);
    });

    test(`test_${action}_that_cannot_be_taken_back_is_said`, async () => {
        const k = await unanswered(action, {refuse: 'the disk is full'});
        assert.match(k.note(), /could not be taken back \(the disk is full\).*may still/);
        await k.live(); // still asked for in the file
        await k.change(['OMEN-PC', 'Brightness', 0], 20);
        assert.deepEqual(k.saves().at(-1), {set: {'lcd-brightness': 20}});
        k.settings['default-action'] = '';
        await k.live();
        assert.match(k.note(), /after all/);
        assert.doesNotMatch(k.note(), /Saved as the Default|The Default is back/);
        await k.pass(3000);
        assert.equal(k.timers.size, 0);
    });

    test(`test_${action}_that_was_done_but_not_cleared_is_not_called_unanswered`, async () => {
        const k = await unanswered(action, {
            settings: {'lcd-brightness': 40},
            before: async page => {
                page.settings['device-brightness'] = {a: 2, b: 1};
                if (action === 'load')
                    page.settings['lcd-brightness'] = 70;
                else
                    page.settings['default-look'] = JSON.stringify({...LOOK, 'lcd-brightness': 40});
                await page.live();
            },
        });
        assert.match(k.note(), action === 'save' ? /Saved as the Default/ : /The Default is back/);
        assert.equal(k.headline(), 'RGB Hub is running');
        assert.equal(k.input('OMEN-PC', 'Brightness', 0).disabled, false);
    });

    test(`test_a_late_${action}_is_said`, async () => {
        for (const how of ['push', 'reply']) {
            const k = await unanswered(action);
            await k.change(['OMEN-PC', 'Brightness', 0], 20);
            assert.doesNotMatch(k.note(), /after all/); // the owner's own change
            if (action === 'save')
                k.settings['default-look'] = JSON.stringify({'lcd-brightness': 50});
            else
                k.settings['lcd-brightness'] = 70; // over the owner's 20
            if (how === 'push')
                await k.live();
            else
                await k.change(['OMEN-PC', 'Screen on'], false);
            assert.match(k.note(), action === 'save'
                ? /saved the Default after all.*may lack/ : /loaded the Default after all.*Check/, how);
        }
    });
}

test('test_time_limit_ends_with_the_request_and_waits_for_a_running_hub', async () => {
    const k = await open();
    assert.equal(k.timers.size, 0);
    k.input('Auto', TITLES.save).click();
    await settle();
    assert.equal(k.timers.size, 1);
    await k.live();
    assert.equal(k.timers.size, 1);
    await k.live({tool: {status: 'stopped'}, status: {}}); // it does it at its next start
    assert.equal(k.timers.size, 0);
    await k.live();
    assert.equal(k.timers.size, 1);
    k.settings['default-action'] = '';
    await k.live();
    assert.equal(k.timers.size, 0);
    assert.match(k.row('Auto', TITLES.save).textContent, /Saved as the Default/);
});

test('test_another_windows_unanswered_request_unlocks_too', async () => {
    const k = await open({settings: {'default-action': 'load'}});
    await k.pass(15000);
    assert.deepEqual(k.saves(), [{set: {'default-action': ''}}]);
    assert.equal(k.input('OMEN-PC', 'Brightness', 0).disabled, false);
    assert.match(k.row('Auto', TITLES.load).textContent, /didn’t answer/);
});

test('test_rows_follow_the_effect', async () => {
    const k = await open({settings: {'device-modes': {'HP Omen 30L': 'Breathing'}}});
    const hidden = () => ['Speed', 'Brightest', 'Dimmest', 'All', 'Front logo']
        .map(title => k.row('OMEN-PC', title).hidden);
    assert.deepEqual(hidden(), [false, false, false, false, false]);
    await k.change(['OMEN-PC', 'Effect'], 2); // Rainbow
    assert.deepEqual(hidden(), [false, true, true, true, true]);
    await k.change(['OMEN-PC', 'Effect'], 0);
    assert.deepEqual(hidden(), [true, true, true, false, false]);
});

test('test_strange_reports_and_values_do_no_harm', async () => {
    const markup = '<img src=x onerror=alert(1)>';
    const k = await open({
        settings: {
            'lcd-brightness': 250, 'lcd-fit': 'stretch', 'device-modes': {'HP Omen 30L': 'Disco', [markup]: 'x'},
            'zone-colours': {'HP Omen 30L/Logo': 'red'}, 'lcd-image': `/x/${markup}.png`,
            'auto-devices': {'OMEN-PC': true},
        },
        status: {
            newer: 1, auto: {app: `${markup}.desktop`, colour: 'url(x)'}, devices: [
                PC, PC, null, 7, {label: 'no id'}, {id: 'constructor', label: markup, connected: true,
                    lights: [null, {name: markup, zones: [markup, 3], modes: 'x'}, {zones: []}]},
                {id: 'half'},
            ],
        },
    });
    assert.deepEqual(k.tabs().map(t => t.textContent), ['Auto', 'OMEN-PC', markup, 'half']);
    // Arrives as text: in the tab's name, the light's title, and the picture's name.
    assert.ok(k.row(markup, markup)); // its zone
    assert.ok(k.panel(markup).querySelectorAll('h2').some(el => el.textContent === markup));
    assert.ok(k.document.querySelector('.picture').textContent.includes(`${markup}.png`));
    assert.deepEqual(k.document.querySelectorAll('img').map(el => el.getAttribute('src'))
        .filter(src => src === 'x'), []);
    assert.equal(k.input('OMEN-PC', 'Fit').value, '0');
    assert.equal(k.input('OMEN-PC', 'Effect').value, '0'); // Static, as the hub's own default
    assert.equal(k.input('OMEN-PC', 'Front logo').value, '#ffffff');
    assert.equal(k.input(markup, 'Lights on').checked, true); // not Object's constructor
    assert.ok(k.row('Auto', 'Now following').textContent.includes(markup));
    assert.equal(k.document.querySelector('.swatch').hidden, true);
    assert.ok(k.headline().startsWith('Lights: '));
});

test('test_connecting_is_tried_again', async () => {
    let tries = 0;
    const k = await open({connect: async () => {
        tries += 1;
        throw new Error('Konfusion did not answer');
    }});
    assert.equal(k.headline(), 'Konfusion is not answering');
    assert.equal(tries, 1);
    await k.pass(2000);
    assert.equal(tries, 2);
});
