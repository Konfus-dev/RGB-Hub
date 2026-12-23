// SPDX-License-Identifier: GPL-3.0-or-later
// The settings page (frontends/web/app.js) with Konfusion's kit, on a small fake DOM and a
// pretended Konfusion.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const {fakeDocument} = require('./fake-dom.cjs');

const WEB = path.join(__dirname, '..', '..', '..', 'frontends', 'web');
const APP = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const KIT = fs.readFileSync(path.join(__dirname, 'konfusion-kit.cjs'), 'utf8');
const SCHEMA = JSON.parse(fs.readFileSync(path.join(WEB, 'settings-schema.json'), 'utf8')).keys;
const DEFAULTS = Object.fromEntries(Object.entries(SCHEMA).map(([key, s]) => [key, s.default]));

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
        gone: [], // pictures whose file is gone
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
    const timers = {setTimeout: fn => (k.timer = fn, 1), clearTimeout() {}};
    const Kit = run(KIT, {document, URL, ...timers});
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
        ['RGB Hub is not running', () => k.live({status: {}})],
        ['RGB Hub is not running', () => k.live({status: null})], // no file yet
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
    await k.live({status: {}});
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
    assert.equal(k.document.querySelectorAll('img').some(el => el.getAttribute('onerror')), false);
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
    k.timer();
    await settle();
    assert.equal(tries, 2);
});
