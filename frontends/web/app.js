// SPDX-License-Identifier: GPL-3.0-or-later
//
// The RGB Hub settings page, shown by Konfusion. It only reads and writes settings; the hub does
// the work and says what it sees in its status report.
//
// Tabs: Auto (every device's auto switch and the Default look), then one tab per device. A device's
// tab is there even while it is unplugged.
//
// Konfusion gives the page its two scripts: `Konfusion` (settings, status and pictures of this
// tool, nothing else) and `Kit` (the controls). Names from devices, apps and files go in as text.

'use strict';

(async () => {
    const {h} = Kit;
    const MAX_PICTURE = 20 * 1024 * 1024; // what Konfusion takes
    const RETRY_MS = 2000;
    const DEFAULT_COLOUR = '#ffffff';
    const DEFAULT_ACTION = 'default-action';
    const DONE = {save: 'Saved as the Default', load: 'The Default is back'};
    const ANSWER_MS = 15000; // for the hub: it needs a second, or about 5 if a write failed
    const NOTICE_MS = 3000; // it has read the settings again by then
    const NO_PICTURE = 'no such picture'; // Konfusion's words
    const FIT_VALUES = ['fill', 'fit'];
    const FIT_LABELS = ['Fill the screen (crop edges)', 'Show the whole image (black bars)'];
    // Shown until the hub has reported its devices once.
    const USUAL_DEVICES = [
        {id: 'OMEN-PC', label: 'OMEN-PC', lcd: true, lights: [], problem: ''},
        {id: 'IQUNIX-KEYBOARD', label: 'IQUNIX-KEYBOARD', lcd: false, lights: [], problem: ''},
    ];
    // Konfusion's words for the hub.
    const NOT_RUNNING = ['idle', 'off', 'stopped', 'failing'];
    const STARTED = ['running', 'ok'];

    let settings = null; // every setting, as last read or saved
    let hub = null; // the hub's report; null while it is not running
    let devices = USUAL_DEVICES; // the last ones the hub reported
    let trouble = {state: 'busy', text: 'Connecting…'}; // why nothing can be changed now, or null
    let online = true; // Konfusion answers
    let asked = null; // {action, sent}: the Default look request made here, until it is done
    let late = null; // the last one given up, see giveUp
    let limit = null; // the timer until giveUp
    let tabs = null;

    // --- what the hub reports --------------------------------------------------------------

    // A hub of another version wrote it, so nothing in it is taken for granted.
    const text = (value, fallback = '') => (typeof value === 'string' && value ? value : fallback);
    const list = value => (Array.isArray(value) ? value : []);
    const texts = value => list(value).filter(item => typeof item === 'string');
    const tables = value => list(value).filter(item => item && typeof item === 'object');

    /**
     * One lighting device of a report. `name` and `zones` are the real names, used as keys when
     * saving; `label` and `zoneLabels` are what to show.
     */
    function readLight(light) {
        const zones = texts(light.zones);
        const modes = texts(light.modes);
        return {
            name: light.name,
            label: text(light.label, light.name),
            zones,
            zoneLabels: zones.map((zone, i) => text(list(light.zone_labels)[i], zone)),
            modes,
            defaultMode: modes.includes(light.default_mode) ? light.default_mode
                : modes.includes('Static') ? 'Static' : modes[0],
            colourless: texts(light.colourless_modes), // effects that ignore colours
            moving: texts(light.speed_modes), // effects that have a speed
            pulsing: texts(light.range_modes), // effects with a dimmest and a brightest
        };
    }

    /** What is wrong with a device right now, or ''. */
    function problemOf(device, label) {
        if (text(device.error))
            return device.error;
        if (!device.connected)
            return `${label} is not connected.`;
        if (device['has-lcd'] && !device.lcd)
            return 'Cooler LCD not found.';
        if (device['has-lcd'] && !device.case)
            return 'The case lights cannot be reached (is OpenRGB running?).';
        return '';
    }

    function readDevices(report) {
        const known = new Map();
        for (const device of tables(report.devices)) {
            if (!text(device.id) || known.has(device.id))
                continue;
            const label = text(device.label, device.id);
            known.set(device.id, {
                id: device.id,
                label,
                lcd: Boolean(device['has-lcd']),
                lights: tables(device.lights).filter(light => text(light.name)).map(readLight),
                problem: problemOf(device, label),
            });
        }
        return [...known.values()];
    }

    // --- settings ---------------------------------------------------------------------------

    const running = () => online && !trouble;

    /** What the hub is asked to do with the Default look, here or in another window, or ''. */
    const request = () =>
        (['save', 'load'].includes(settings?.[DEFAULT_ACTION]) ? settings[DEFAULT_ACTION] : '');

    /** The hub is saving or loading the Default look. It reads or replaces every setting
     * meanwhile, so none is changed until it is done, or has taken too long. */
    const working = () => Boolean(asked || (request() && !late?.open));

    const ready = () => running() && !working();

    /** One entry of a table setting (zone-colours, device-modes, ...). */
    function getEntry(key, name, fallback) {
        return Object.hasOwn(settings[key], name) ? settings[key][name] : fallback;
    }

    const saves = new Map(); // setting -> {last: the end of its last save, next: the waiting one}
    const unfinished = new Set(); // every save not answered yet, the waiting ones too

    /**
     * Save `changes` with `send`, one save of a setting at a time. What changes meanwhile goes out
     * together in the next one, so holding an arrow key on a slider never piles up saves.
     */
    function save(key, changes, send) {
        // A slider still held or a colour dialog still open when the request was made.
        if (key !== DEFAULT_ACTION && working())
            return Promise.reject(new Error(headline().text));
        if (!saves.has(key))
            saves.set(key, {last: Promise.resolve(), next: null});
        const line = saves.get(key);
        if (!line.next) {
            const next = {changes: {}};
            next.done = line.last.then(async () => {
                line.next = null;
                if (!running())
                    throw new Error(headline().text);
                take(await send(next.changes), key);
                show();
            });
            line.next = next;
            unfinished.add(next.done);
            line.last = next.done.catch(() => {}).then(() => unfinished.delete(next.done));
        }
        Object.assign(line.next.changes, changes);
        return line.next.done;
    }

    const setSetting = (key, value) =>
        save(key, {[key]: value}, changes => konfusion.settings.set(changes));

    /** Only these entries are sent, and merged into the table as it is then: a page that is a
     * moment behind never undoes another change. */
    const setEntries = (key, entries) =>
        save(key, entries, changes => konfusion.settings.merge(key, changes));

    /** Ask the hub to save or load the Default look, after every change made before. */
    async function askForDefault(action) {
        // None is added meanwhile: `asked` is set.
        const before = await Promise.allSettled([...unfinished]);
        if (before.some(({status: how}) => how === 'rejected'))
            throw new Error('A change made just before could not be saved, so nothing was done. ' +
                'Check your settings and try again.');
        await setSetting(DEFAULT_ACTION, action);
    }

    const defaultRows = {}; // 'save' and 'load' -> its row on the Auto tab
    const say = (action, words, kind) => defaultRows[action]?.setNote(words, kind);

    function defaultLook(all) {
        try {
            return Object.entries(JSON.parse(all['default-look']) ?? {});
        } catch {
            return [];
        }
    }

    const same = (a, b) => {
        const plain = value => JSON.stringify(value && typeof value === 'object' &&
            !Array.isArray(value) ? Object.entries(value).sort() : value);
        return plain(a) === plain(b);
    };

    /** `fresh` are the settings now; `saved`, the one this page has just changed. A request that
     * was given up may still be carried out: then the owner is told. */
    function take(fresh, saved = '') {
        if (late && settings) {
            const changed = key => key !== saved && !same(fresh[key], settings[key]);
            const saw = late.action === 'save' ? changed('default-look')
                : defaultLook(fresh).some(([key, value]) => changed(key) && same(fresh[key], value));
            if (saw) {
                late.told = true;
                say(late.action, late.action === 'save'
                    ? 'RGB Hub saved the Default after all. It may lack the changes you made since.'
                    : 'RGB Hub loaded the Default after all. Check the changes you made since.',
                'error');
            }
        }
        settings = fresh;
    }

    /**
     * The hub has not finished a request in time, so the page is unlocked. The request is taken
     * back first: done later, it would replace what the owner changes from now on.
     */
    async function giveUp() {
        limit = null;
        const action = request();
        asked = null;
        // open: still asked for in the settings. resting: too early for a new request, which the
        // hub could take for this one. told: the owner knows how it ended.
        const mine = late = {action, open: true, resting: true, told: false};
        const look = defaultLook(settings);
        if (look.length && look.every(([key, value]) => same(settings[key], value))) {
            mine.told = true; // it is done, and only the hub's note of that is missing
            say(action, DONE[action], 'saved');
        } else {
            say(action, 'RGB Hub didn’t answer. Taking the request back…', 'error');
        }
        show();
        let words = 'RGB Hub didn’t answer, so the request was taken back. You can try again.';
        try {
            await setSetting(DEFAULT_ACTION, '');
        } catch (error) {
            mine.stuck = true;
            words = `RGB Hub didn’t answer, and the request could not be taken back (${error.message}). ` +
                'It may still be done, and replace or leave out what you change now.';
        }
        if (late === mine && !mine.told)
            say(action, words, 'error');
        setTimeout(() => {
            mine.resting = false;
            show();
        }, NOTICE_MS);
    }

    /** Notice what became of a request, and how long it takes. */
    function followRequest() {
        if (!request()) {
            if (asked?.sent) {
                say(asked.action, DONE[asked.action], 'saved');
                asked = null;
            }
            if (late?.open) {
                late.open = false;
                if (late.stuck && !late.told) {
                    late.told = true;
                    say(late.action, 'RGB Hub is done with it after all. Check your latest changes.',
                        'error');
                }
            }
        }
        const due = running() && request() && !late?.open;
        if (due && !limit) {
            limit = setTimeout(giveUp, ANSWER_MS);
        } else if (!due && limit) {
            clearTimeout(limit);
            limit = null;
        }
    }

    // --- rows ---------------------------------------------------------------------------------

    // Each builder gets `shows`, a list, and adds functions that bring its part up to date.

    /** One setting. spec: see Kit.control. `usable`: false while it has no effect. */
    function settingRow(shows, spec, read, write, usable = () => true) {
        const row = Kit.settingRow(spec, {value: read(), save: async value => {
            await write(value);
            return read();
        }});
        shows.push(() => {
            row.show(read());
            row.setDisabled(!ready() || !usable());
        });
        return row.el;
    }

    /** A plain setting (lcd-enabled, lcd-brightness, ...). */
    const plainRow = (shows, key, spec, usable) =>
        settingRow(shows, spec, () => settings[key], value => setSetting(key, value), usable);

    /** One entry of a table setting. `fallback` is what a missing entry means. */
    const entryRow = (shows, key, name, fallback, spec) =>
        settingRow(shows, spec, () => getEntry(key, name, fallback),
            value => setEntries(key, {[name]: value}));

    const percent = (label, hint) => ({label, hint, control: 'slider', min: 0, max: 100, step: 1});

    // --- Cooler LCD (on the OMEN-PC tab) ------------------------------------------------------

    function lcdGroup(shows) {
        const group = Kit.group('Cooler LCD',
            'The round screen on the CPU cooler. Without an image it shows the OMEN logo.');
        group.add(plainRow(shows, 'lcd-enabled',
            {label: 'Screen on', hint: 'Off shows a black screen', control: 'switch'}));

        // Pictures Konfusion has none for: the file is gone, can't be read or is too large.
        // Left out of the ones used before, and asked for again by lookAgain.
        const unseen = new Set();
        const notShown = h('p', {class: 'banner banner-warn', role: 'status', hidden: true,
            text: '⚠ The chosen image can’t be shown here: its file is missing, can’t be read or ' +
                'is larger than 20 MB. Choose another one, or clear it.'});
        const picker = Kit.picturePicker({
            title: 'Image',
            accept: 'image/png,image/jpeg,image/gif,image/bmp,image/webp',
            getValue: () => settings['lcd-image'],
            getRecent: () => settings['lcd-recent-images'].filter(path => !unseen.has(path)),
            url: async path => {
                if (unseen.has(path))
                    throw new Error(NO_PICTURE);
                try {
                    return URL.createObjectURL(await konfusion.files.blob(path));
                } catch (error) {
                    if (error.message === NO_PICTURE) {
                        unseen.add(path);
                        showPictures();
                    }
                    throw error;
                }
            },
            onUpload: async file => {
                if (!file.size)
                    throw new Error('the file is empty');
                if (file.size > MAX_PICTURE)
                    throw new Error('it is larger than 20 MB. Choose a smaller picture.');
                const path = await konfusion.files.put(file);
                unseen.delete(path);
                // Read again: another window may have added one.
                const now = await konfusion.settings.get();
                await setSetting('lcd-recent-images',
                    Kit.recent.push(now['lcd-recent-images'], path));
                return path;
            },
            onPick: path => setSetting('lcd-image', path),
            onClear: () => setSetting('lcd-image', ''),
        });
        group.add(picker.el);
        group.add(notShown);

        function showPictures() {
            picker.update();
            notShown.hidden = !unseen.has(settings['lcd-image']);
        }

        /** The pictures that could not be shown may be there again. */
        function lookAgain() {
            for (const path of unseen) {
                if (path !== settings['lcd-image'] && !settings['lcd-recent-images'].includes(path)) {
                    unseen.delete(path);
                    continue;
                }
                konfusion.files.blob(path).then(() => {
                    if (unseen.delete(path))
                        showPictures();
                }, () => {});
            }
        }

        const fit = () => Math.max(0, FIT_VALUES.indexOf(settings['lcd-fit']));
        group.add(settingRow(shows, {label: 'Fit', control: 'choice', options: FIT_LABELS},
            () => FIT_LABELS[fit()],
            label => setSetting('lcd-fit', FIT_VALUES[FIT_LABELS.indexOf(label)])));
        group.add(plainRow(shows, 'lcd-brightness', percent('Brightness')));

        let last = ''; // the settings when lookAgain was last due; '' while the hub is away
        shows.push(() => {
            const now = running() ? JSON.stringify(settings) : '';
            if (now && now !== last)
                lookAgain();
            last = now;
            picker.setDisabled(!ready());
            showPictures();
            picker.el.classList.toggle('whole', fit() === 1);
        });
        return group.el;
    }

    // --- device tabs --------------------------------------------------------------------------

    /** One lighting device: an effect, a colour for all, and a colour per zone. */
    function lightGroup(shows, light) {
        const group = Kit.group(light.label);
        const add = row => (group.add(row), row);
        const mode = () => {
            const saved = getEntry('device-modes', light.name, light.defaultMode);
            return light.modes.includes(saved) ? saved : light.defaultMode;
        };
        const zoneKey = zone => `${light.name}/${zone}`;
        const zoneColour = zone => {
            const saved = getEntry('zone-colours', zoneKey(zone), DEFAULT_COLOUR);
            return /^#[0-9a-f]{6}$/i.test(saved) ? saved.toLowerCase() : DEFAULT_COLOUR;
        };
        const colourRow = (label, hint, zones) => add(settingRow(shows,
            {label, hint, control: 'colour'},
            () => zoneColour(zones[0]),
            hex => setEntries('zone-colours',
                Object.fromEntries(zones.map(zone => [zoneKey(zone), hex.toUpperCase()])))));

        if (light.modes.length) {
            add(settingRow(shows, {label: 'Effect', control: 'choice', options: light.modes},
                mode, value => setEntries('device-modes', {[light.name]: value})));
        }

        // Only there for effects that use them.
        const speed = add(entryRow(shows, 'device-speeds', light.name, 50,
            percent('Speed', 'How fast the effect moves')));
        const range = [
            add(entryRow(shows, 'device-max-brightness', light.name, 100,
                percent('Brightest', 'The top of each pulse'))),
            add(entryRow(shows, 'device-min-brightness', light.name, 0,
                percent('Dimmest', 'The bottom of each pulse'))),
        ];

        const colours = light.zones.map((zone, i) => [light.zoneLabels[i], '', [zone]]);
        if (colours.length > 1)
            colours.unshift(['All', 'Set every colour below at once', light.zones]);
        const colourRows = colours.map(colour => colourRow(...colour));

        shows.push(() => {
            speed.hidden = !light.moving.includes(mode());
            for (const row of range)
                row.hidden = !light.pulsing.includes(mode());
            for (const row of colourRows)
                row.hidden = light.colourless.includes(mode());
        });
        return group.el;
    }

    /** One device's tab: for the OMEN PC its cooler LCD, then its lights. */
    function devicePage(shows, {id, lcd}) {
        const warning = h('p', {class: 'banner banner-warn'});
        shows.push(() => {
            const problem = running() ? devices.find(device => device.id === id)?.problem : '';
            warning.textContent = problem ? `⚠ ${problem}` : '';
            warning.hidden = !problem;
        });
        const lights = Kit.group('Lights');
        lights.add(entryRow(shows, 'device-enabled', id, true,
            {label: 'Lights on', control: 'switch'}));
        lights.add(entryRow(shows, 'device-brightness', id, 100, percent('Brightness')));
        return [warning, lcd ? lcdGroup(shows) : [], lights.el].flat();
    }

    // --- Auto tab -----------------------------------------------------------------------------

    function autoPage(shows) {
        const group = Kit.group('Auto mode',
            'Match your devices to the app you are using. With nothing in focus, or an app ' +
            'without an icon, they match the desktop: its wallpaper and colour. Your normal ' +
            'settings show while this window has focus.');
        const ids = devices.map(device => device.id);
        const follows = id => getEntry('auto-devices', id, false);
        // On while every device follows; flipping it sets them all.
        group.add(settingRow(shows, {label: 'Auto mode', hint: 'Every device', control: 'switch'},
            () => ids.length > 0 && ids.every(follows),
            on => setEntries('auto-devices', Object.fromEntries(ids.map(id => [id, on]))),
            () => ids.length > 0));

        // What auto mode last picked up, as the hub reports it.
        const swatch = h('span', {class: 'swatch'});
        const now = Kit.row({title: 'Now following', controls: [swatch]});
        group.add(now.el);
        shows.push(() => {
            const app = text(hub?.auto?.app);
            const colour = text(hub?.auto?.colour);
            now.el.hidden = !running() || !ids.some(follows);
            now.setSubtitle(app ? app.replace(/\.desktop$/, '')
                : colour ? 'Nothing in focus (desktop look)' : 'Your normal settings');
            swatch.hidden = !/^#[0-9a-f]{6}$/i.test(colour);
            swatch.style.background = swatch.hidden ? '' : colour;
        });

        const each = Kit.group('Per device');
        for (const {id, label, lcd} of devices) {
            each.add(entryRow(shows, 'auto-devices', id, false, {label, control: 'switch'}));
            if (!lcd)
                continue;
            for (const row of [
                plainRow(shows, 'auto-lights', {label: 'Lights follow the app', control: 'switch',
                    hint: 'Uses the main colour of the app’s icon'}, () => follows(id)),
                plainRow(shows, 'auto-lcd', {label: 'LCD shows the app', control: 'switch',
                    hint: 'Puts the app’s icon on the cooler screen'}, () => follows(id)),
            ]) {
                row.classList.toggle('indent', true);
                each.add(row);
            }
        }
        return [group.el, ids.length ? each.el : [], defaultGroup(shows)].flat();
    }

    /** The Default look: what every device shows once the hub stops. */
    function defaultGroup(shows) {
        const group = Kit.group('Default look',
            'Shown on every device when RGB Hub stops (shutting down, logging out, or being ' +
            'switched off), so whatever starts next shows it too. The keyboard keeps it by ' +
            'itself; the cooler screen keeps the last picture sent. With no Default saved: ' +
            'purple lights and Spike on the screen.');

        function requestRow({title, subtitle, label, action}) {
            const button = h('button', {class: 'btn', type: 'button', text: label});
            const row = Kit.row({title, subtitle, controls: [button]});
            button.addEventListener('click', async () => {
                const mine = asked = {action, sent: false};
                late = null;
                say(action, 'Asking RGB Hub…');
                show();
                try {
                    await askForDefault(action);
                    mine.sent = true;
                } catch (error) {
                    asked = null;
                    say(action, error.message, 'error');
                    show();
                }
            });
            group.add(row.el);
            defaultRows[action] = row;
            return row;
        }

        const saveRow = requestRow({title: 'Save current look as Default', label: 'Save',
            action: 'save'});
        const loadRow = requestRow({title: 'Go back to the Default', label: 'Load',
            subtitle: 'Makes the Default each device’s own settings again',
            action: 'load'});

        shows.push(() => {
            const free = ready() && !late?.resting;
            saveRow.setDisabled(!free);
            loadRow.setDisabled(!free || !hub['has-default']);
            saveRow.setSubtitle(hub ? 'Each device’s own settings, as on its tab'
                : 'Needs RGB Hub running');
        });
        return group.el;
    }

    // --- the page -----------------------------------------------------------------------------

    const parts = new Map(); // id -> {el, made, shows}

    /** A part of the page, built again only when `from`, what it is made from, changed. */
    function part(id, from, build) {
        if (!parts.has(id))
            parts.set(id, {el: h('div'), made: '', shows: []});
        const mine = parts.get(id);
        const made = JSON.stringify(from);
        if (mine.made !== made) {
            mine.made = made;
            mine.shows = [];
            mine.el.replaceChildren(...build(mine.shows));
        }
        return mine.el;
    }

    /** Make `wanted` the children of `el`. The one with the focus is not touched: an element
     * that is moved loses it. */
    function arrange(el, wanted) {
        for (const child of [...el.children]) {
            if (!wanted.includes(child))
                child.remove();
        }
        if (wanted.every((child, i) => el.children[i] === child))
            return;
        const focused = wanted.find(child => child.contains(document.activeElement)) ?? null;
        const at = focused ? wanted.indexOf(focused) : wanted.length;
        wanted.forEach((child, i) => {
            if (i !== at)
                el.insertBefore(child, i < at ? focused : null);
        });
    }

    /** A device's tab. Its lights come and go with their connection, each by itself; the rest
     * stays. */
    function deviceTab(device) {
        const {id, label, lcd, lights} = device;
        const all = part(`lights/${id}`, [], () => []);
        const names = lights.map(light => light.name);
        arrange(all, lights.map((light, i) => {
            const nth = names.slice(0, i).filter(name => name === light.name).length; // two RAM sticks
            return part(`light/${JSON.stringify([id, light.name, nth])}`, light,
                shows => [lightGroup(shows, light)]);
        }));
        const halves = [part(`device/${id}`, [lcd], shows => devicePage(shows, device)), all];
        return {id: `device/${id}`, label, page: part(`tab/${id}`, [], () => halves)};
    }

    function headline() {
        if (!online)
            return {state: 'off', text: 'Konfusion is not answering'};
        if (trouble)
            return trouble;
        if (working())
            return {state: 'busy', text: 'RGB Hub is working on the Default look…'};
        if (late && !late.told)
            return {state: 'warn', text: 'RGB Hub didn’t answer. See Default look on the Auto tab.'};
        if (!devices.length)
            return {state: 'warn', text: 'RGB Hub found no devices'};
        const problems = devices.map(device => device.problem).filter(Boolean);
        return problems.length ? {state: 'warn', text: `Lights: ${problems.join(' ')}`}
            : {state: 'ok', text: 'RGB Hub is running'};
    }

    /** Bring everything on the page up to date. */
    function show() {
        followRequest();
        status.set(headline());
        for (const {shows} of parts.values())
            shows.forEach(fn => fn());
    }

    function onLive({tool, settings: fresh, settings_error, status: report, status_error}) {
        hub = !NOT_RUNNING.includes(tool?.status) && Array.isArray(report?.devices) ? report : null;
        if (hub)
            devices = readDevices(hub);
        else
            late = null; // it carries out what is still asked for when it starts
        if (fresh)
            take(fresh);
        if (!fresh)
            trouble = {state: 'fail', text: `Your settings can’t be read: ${settings_error}`};
        else if (!hub && status_error)
            trouble = {state: 'fail', text: `RGB Hub’s status can’t be read: ${status_error}`};
        else if (!hub && STARTED.includes(tool?.status))
            trouble = {state: 'busy', text: 'RGB Hub is starting…'}; // it has reported nothing yet
        else
            trouble = hub ? null : {state: 'off', text: 'RGB Hub is not running'};

        if (settings) {
            const items = [
                {id: 'auto', label: 'Auto', page: part('auto',
                    devices.map(({id, label, lcd}) => [id, label, lcd]), autoPage)},
                ...devices.map(deviceTab),
            ];
            if (tabs) {
                tabs.setItems(items);
            } else {
                tabs = Kit.tabs({items, selected: 'auto', onSelect() {}});
                page.append(tabs.el);
            }
        }
        show();
    }

    const page = document.getElementById('page');
    const status = Kit.statusLine();
    page.append(status.el);
    show();

    let konfusion = null;
    while (!konfusion) {
        try {
            konfusion = await Konfusion.connect();
        } catch {
            status.set({state: 'fail', text: 'Konfusion is not answering'});
            await new Promise(done => setTimeout(done, RETRY_MS));
        }
    }
    konfusion.onLive(onLive);
    konfusion.onConnection(now => {
        online = now;
        show();
    });
})();
