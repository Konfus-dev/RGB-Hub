// SPDX-License-Identifier: GPL-3.0-or-later
//
// Tells the RGB Hub service which app has focus, for auto mode. Only GNOME
// Shell knows that. Nothing here is visible: RGB Hub is set up on its page in
// Konfusion, or in ~/.config/rgbhub/settings.json.
//
// The app's id (such as firefox.desktop; nothing when no app has focus) goes
// into a small file in the session's runtime folder, which the service
// watches (service/rgbhub/platforms/gnome/focus.py).

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// Focus is on "nothing" for an instant whenever a menu or the overview
// opens. Only report "nothing in focus" once it has lasted this long.
const NO_FOCUS_DELAY_MS = 800;

export default class RgbHubExtension extends Extension {
    enable() {
        this._startFocusTracking();
    }

    disable() {
        this._stopFocusTracking();
    }

    _startFocusTracking() {
        this._file = Gio.File.new_for_path(GLib.build_filenamev(
            [GLib.get_user_runtime_dir(), 'rgbhub', 'focused-app']));
        this._written = null; // what the file says, as far as we know
        this._failed = false;
        this._tracker = Shell.WindowTracker.get_default();
        this._focusId = this._tracker.connect('notify::focus-app', () => this._publishFocus());
        // Forget whatever app the last session ended on, then report afresh.
        this._report('');
        this._publishFocus();
    }

    _stopFocusTracking() {
        this._cancelNoFocusTimer();
        if (this._focusId)
            this._tracker.disconnect(this._focusId);
        this._focusId = null;
        this._report('');
        this._tracker = this._file = null;
    }

    _cancelNoFocusTimer() {
        if (this._noFocusTimer)
            GLib.source_remove(this._noFocusTimer);
        this._noFocusTimer = null;
    }

    _publishFocus() {
        this._cancelNoFocusTimer();
        const id = this._tracker.focus_app?.get_id() ?? '';
        if (id) {
            this._report(id);
            return;
        }
        // Nothing has focus. Wait, then report it only if still true: the
        // service then shows the idle look (the wallpaper and its colour).
        this._noFocusTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, NO_FOCUS_DELAY_MS, () => {
            this._noFocusTimer = null;
            if (!this._tracker.focus_app)
                this._report('');
            return GLib.SOURCE_REMOVE;
        });
    }

    _report(id) {
        if (id === this._written)
            return;
        try {
            // The service makes this folder too; whoever comes first.
            GLib.mkdir_with_parents(this._file.get_parent().get_path(), 0o700);
            // The newline matters: GJS cannot write a file without any contents.
            this._file.replace_contents(new TextEncoder().encode(`${id}\n`), null, false,
                Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
            this._written = id;
            this._failed = false;
        } catch (error) {
            if (!this._failed) // once, not at every change of focus
                console.error(`RGB Hub: could not report the app in focus: ${error}`);
            this._failed = true;
        }
    }
}
