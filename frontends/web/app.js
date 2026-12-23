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
    const FIT_VALUES = ['fill', 'fit'];
    const FIT_LABELS = ['Fill the screen (crop edges)', 'Show the whole image (black bars)'];
    // Shown until the hub has reported its devices once.
    const USUAL_DEVICES = [
        {id: 'OMEN-PC', label: 'OMEN-PC', lcd: true, lights: [], problem: ''},
        {id: 'IQUNIX-KEYBOARD', label: 'IQUNIX-KEYBOARD', lcd: false, lights: [], problem: ''},
    ];
    const NOT_RUNNING = ['idle', 'off', 'stopped', 'failing']; // Konfusion's words for the hub

    let settings = null; // every setting, as last read or saved
    let hub = null; // the hub's report; null while it is not running
    let devices = USUAL_DEVICES; // the last ones the hub reported
    let trouble = {state: 'busy', text: 'Connecting…'}; // why nothing can be changed now, or null
    let online = true; // Konfusion answers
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

    const ready = () => online && !trouble;

    /** One entry of a table setting (zone-colours, device-modes, ...). */
    function getEntry(key, name, fallback) {
        return Object.hasOwn(settings[key], name) ? settings[key][name] : fallback;
    }

    const saves = new Map(); // setting -> {last: the end of its last save, next: the waiting one}

    /**
     * Save `changes` with `send`, one save of a setting at a time. What changes meanwhile goes out
     * together in the next one, so holding an arrow key on a slider never piles up saves.
     */
    function save(key, changes, send) {
        if (!saves.has(key))
            saves.set(key, {last: Promise.resolve(), next: null});
        const line = saves.get(key);
        if (!line.next) {
            const next = {changes: {}};
            next.done = line.last.then(async () => {
                line.next = null;
                if (!ready())
                    throw new Error(headline().text);
                settings = await send(next.changes);
                show();
            });
            line.next = next;
            line.last = next.done.catch(() => {});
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

        const gone = new Set(); // pictures used before whose file is not there any more
        const picker = Kit.picturePicker({
            title: 'Image',
            accept: 'image/png,image/jpeg,image/gif,image/bmp,image/webp',
            getValue: () => settings['lcd-image'],
            getRecent: () => settings['lcd-recent-images'].filter(path => !gone.has(path)),
            url: async path => {
                try {
                    return URL.createObjectURL(await konfusion.files.blob(path));
                } catch (error) {
                    if (error.message === 'no such picture' && !gone.has(path)) {
                        gone.add(path);
                        picker.update();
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
                gone.delete(path);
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

        const fit = () => Math.max(0, FIT_VALUES.indexOf(settings['lcd-fit']));
        group.add(settingRow(shows, {label: 'Fit', control: 'choice', options: FIT_LABELS},
            () => FIT_LABELS[fit()],
            label => setSetting('lcd-fit', FIT_VALUES[FIT_LABELS.indexOf(label)])));
        group.add(plainRow(shows, 'lcd-brightness', percent('Brightness')));

        shows.push(() => {
            picker.setDisabled(!ready()); // shows the pictures as well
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
            const problem = ready() ? devices.find(device => device.id === id)?.problem : '';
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
            'without an icon, they match the desktop: its wallpaper and colour.');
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
            now.el.hidden = !ready() || !ids.some(follows);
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
        let asked = null; // {row, done}: the request the hub is working on

        function requestRow({title, subtitle, label, action, done}) {
            const button = h('button', {class: 'btn', type: 'button', text: label});
            const row = Kit.row({title, subtitle, controls: [button]});
            button.addEventListener('click', async () => {
                asked = {row, done, sent: false};
                row.setNote('Asking RGB Hub…');
                show();
                try {
                    await setSetting(DEFAULT_ACTION, action);
                    asked.sent = true;
                } catch (error) {
                    asked = null;
                    row.setNote(error.message, 'error');
                    show();
                }
            });
            group.add(row.el);
            return row;
        }

        const saveRow = requestRow({title: 'Save current look as Default', label: 'Save',
            action: 'save', done: 'Saved as the Default'});
        const loadRow = requestRow({title: 'Go back to the Default', label: 'Load',
            subtitle: 'Makes the Default each device’s own settings again',
            action: 'load', done: 'The Default is back'});

        shows.push(() => {
            const waiting = settings[DEFAULT_ACTION] !== ''; // the hub clears it when it is done
            if (asked?.sent && !waiting) {
                asked.row.setNote(asked.done, 'saved');
                asked = null;
            }
            const free = ready() && !asked && !waiting;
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

    /** A device's tab. Its lights come and go with their connection; the rest stays. */
    function deviceTab(device) {
        const {id, label, lcd, lights} = device;
        const halves = [
            part(`device/${id}`, [lcd], shows => devicePage(shows, device)),
            part(`lights/${id}`, lights, shows => lights.map(light => lightGroup(shows, light))),
        ];
        return {id: `device/${id}`, label, page: part(`tab/${id}`, [], () => halves)};
    }

    function headline() {
        if (!online)
            return {state: 'off', text: 'Konfusion is not answering'};
        if (trouble)
            return trouble;
        if (!devices.length)
            return {state: 'warn', text: 'RGB Hub found no devices'};
        const problems = devices.map(device => device.problem).filter(Boolean);
        return problems.length ? {state: 'warn', text: `Lights: ${problems.join(' ')}`}
            : {state: 'ok', text: 'RGB Hub is running'};
    }

    /** Bring everything on the page up to date. */
    function show() {
        status.set(headline());
        for (const {shows} of parts.values())
            shows.forEach(fn => fn());
    }

    function onLive({tool, settings: fresh, settings_error, status: report, status_error}) {
        settings = fresh ?? settings;
        hub = !NOT_RUNNING.includes(tool?.status) && Array.isArray(report?.devices) ? report : null;
        if (hub)
            devices = readDevices(hub);
        if (!fresh)
            trouble = {state: 'fail', text: `Your settings can’t be read: ${settings_error}`};
        else if (!hub && status_error)
            trouble = {state: 'fail', text: `RGB Hub’s status can’t be read: ${status_error}`};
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
