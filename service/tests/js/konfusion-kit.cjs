// Konfusion's kit, copied from its repo at 2081b95 (Hub/konfusion/web/kit.js) for page.test.cjs.
// Konfusion serves its own to the page; this copy is never installed or edited. Renew it when the
// page needs something newer.
// Konfusion's kit: the controls the window and the plugins' pages are built from. Its look is
// kit.css. In a page: <link rel="stylesheet" href="_kit/kit.css"> and
// <script src="_kit/kit.js">. Plain JS, no build step, nothing else needed.
//
// Every text goes in as text, never as markup.
//
// A control says "change" when the user is done with it (a slider let go, a colour chosen): save
// then, not at every "input" event.
"use strict";

const Kit = (() => {
  const STATES = ["ok", "warn", "fail", "off", "busy"];
  const MAX_RECENT = 8;
  let uid = 0;

  // An element: `props` are its properties and attributes, `class`, `text`, and `on` (listeners).
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
      else if (k in el && typeof v !== "string") el[k] = v;
      else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of children.flat(Infinity)) {
      if (c === null || c === undefined || c === false) continue;
      el.append(typeof c === "object" ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  // New children for `el`; the focus stays on the one that has it, if that is still there.
  function refill(el, children) {
    const had = document.activeElement;
    el.replaceChildren(...children);
    if (had && children.some((c) => c.contains(had))) had.focus();
  }

  // A line that says how something went. It is there, empty, from the start: a screen reader reads
  // out what changes in it.
  function note(cls) { return h("div", { class: "field-note " + (cls || ""), "aria-live": "polite" }); }

  // cls: "" , "error" or "saved" (which goes away by itself).
  function setNote(el, text, cls) {
    el.textContent = text || "";
    el.className = "field-note " + (cls || "");
    clearTimeout(el._timer);
    if (cls === "saved") el._timer = setTimeout(() => { el.textContent = ""; }, 2500);
  }

  const colour = {
    // "#RRGGBB", "#RGB", with or without the "#" -> "#rrggbb"; anything else -> "#000000".
    normal(hex) {
      const m = /^#?([0-9a-f]{6}|[0-9a-f]{3})$/i.exec(typeof hex === "string" ? hex : "");
      if (!m) return "#000000";
      const digits = m[1].length === 3 ? [...m[1]].map((c) => c + c).join("") : m[1];
      return "#" + digits.toLowerCase();
    },
  };

  const recent = {
    // A new list: `path` first, no path twice, at most `max`.
    push(list, path, max = MAX_RECENT) {
      return [path, ...list.filter((p) => p !== path)].slice(0, max);
    },
  };

  // --- controls ------------------------------------------------------------------------------

  // One control for a setting. spec: { control, options (choice), min, max, step (slider, number) }
  // -> { el (an element, or a list), input (the form element), event, read(), write(value) }.
  function control(spec, id) {
    const step = spec.step === null || spec.step === undefined ? "any" : String(spec.step);
    switch (spec.control) {
      case "switch": {
        const el = h("input", { type: "checkbox", class: "switch", id, role: "switch" });
        return { el, input: el, event: "change", read: () => el.checked,
                 write: (v) => { el.checked = v === true; } };
      }
      case "slider": {
        if (typeof spec.min !== "number" || typeof spec.max !== "number") {
          throw new TypeError("a slider needs min and max");
        }
        const el = h("input", { type: "range", id, min: String(spec.min), max: String(spec.max), step });
        const out = h("output", { class: "range-value", for: id });
        el.addEventListener("input", () => { out.textContent = el.value; });
        return { el: [el, out], input: el, event: "change", read: () => Number(el.value),
                 write: (v) => { el.value = String(typeof v === "number" ? v : spec.min); out.textContent = el.value; } };
      }
      case "number": {
        const el = h("input", { type: "number", id, step });
        if (typeof spec.min === "number") el.setAttribute("min", String(spec.min));
        if (typeof spec.max === "number") el.setAttribute("max", String(spec.max));
        return { el, input: el, event: "change",
                 read: () => (el.value.trim() === "" ? null : Number(el.value)),
                 write: (v) => { el.value = typeof v === "number" ? String(v) : ""; } };
      }
      case "choice": {
        if (!Array.isArray(spec.options)) throw new TypeError("a choice needs options");
        const blank = h("option", { value: "", text: "—", disabled: true, hidden: true });
        const el = h("select", { id }, blank,
          spec.options.map((o, i) => h("option", { value: String(i), text: String(o) })));
        return { el, input: el, event: "change",
                 read: () => spec.options[Number(el.value)],
                 write: (v) => {
                   const i = spec.options.indexOf(v);
                   el.value = i >= 0 ? String(i) : "";
                 } };
      }
      case "colour": {
        const el = h("input", { type: "color", id });
        return { el, input: el, event: "change", read: () => el.value,
                 write: (v) => { el.value = colour.normal(v); } };
      }
      case "file":
      case "text": {
        const el = h("input", { type: "text", id, spellcheck: "false",
                                placeholder: spec.control === "file" ? "Path to a file" : null });
        return { el, input: el, event: "change", read: () => el.value,
                 write: (v) => { el.value = typeof v === "string" ? v : ""; } };
      }
      default:
        throw new TypeError("unknown control '" + spec.control + "'");
    }
  }

  // --- rows and groups -------------------------------------------------------------------------

  // Words on the left, controls (from control(), or elements) on the right. The words are the
  // label of the first control. setNote(text, cls): how it went (see setNote), under the row.
  function row({ title, subtitle, controls = [], msg = note() }) {
    const inputs = controls.map((c) => c.input || c);
    const id = inputs.length ? inputs[0].id : "";
    const hint = h("span", { class: "field-hint" });
    const el = h("div", { class: "field" },
      h(id ? "label" : "div", { for: id || null, class: "field-label" }, h("span", { text: title }), hint),
      h("div", { class: "field-control" }, controls.map((c) => c.el || c)), msg);

    function setSubtitle(text) {
      if (hint.textContent !== (text || "")) hint.textContent = text || "";
      hint.hidden = !text;
    }
    setSubtitle(subtitle);
    return { el, setSubtitle, setNote: (text, cls) => setNote(msg, text, cls),
             setDisabled(b) { for (const i of inputs) i.disabled = !!b; } };
  }

  // One setting: its control, saved when the user has changed it, and how that went.
  //   spec: what control() takes, with label and hint;  value: what is saved now
  //   save(wanted) -> a promise of the value as it is now saved; an error of it is shown
  // -> { el, setDisabled(b), show(value) }. show: the value as Konfusion has it now, at any time; it
  // is not written over what the user is changing, nor while a save is on its way. A row that is
  // disabled says what is saved.
  function settingRow(spec, { id = "kit-field-" + (++uid), value, save }) {
    const c = control(spec, id);
    const line = row({ title: spec.label, subtitle: spec.hint, controls: [c] });
    let saved = value;
    let shown;            // the one of them the control was last given,
    let untouched;        // and what it then said
    let wanted;           // the last one sent
    let count = 0;        // of saves: only the last one settles what the control says
    let answered = 0;     // the newest save that went well
    let saving = false;

    function write() {
      c.write(saved);
      shown = saved;
      untouched = c.read();
    }
    write();

    c.input.addEventListener(c.event, async () => {
      const mine = ++count;
      const sent = wanted = c.read();
      let error = "";
      saving = true;
      line.setNote("Saving…", "saved");
      try {
        const now = await save(sent);
        if (mine > answered) {
          answered = mine;
          saved = now;
        }
      } catch (e) {
        error = e.message;
      }
      if (mine !== count) return;
      saving = false;
      if (c.read() === sent) write();   // else the user has gone on changing it
      line.setNote(error || "Saved", error ? "error" : "saved");
    });
    if (c.input.type === "text") {
      c.input.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        if (saving) c.write(wanted);
        else write();
        c.input.blur();
      });
    }
    return {
      el: line.el,
      setDisabled(b) {
        line.setDisabled(b);
        if (b && !saving) write();      // nobody can finish changing it now
      },
      show(now) {
        saved = now;
        if (!saving && (c.input.disabled || (saved !== shown && c.read() === untouched))) write();
      },
    };
  }

  function group(title, description) {
    const card = h("div", { class: "card" });
    const el = h("section", { class: "group" }, title ? h("h2", { text: title }) : null,
      description ? h("p", { class: "subtitle small", text: description }) : null, card);
    return { el, add(rowEl) { card.append(rowEl); } };
  }

  // --- tabs --------------------------------------------------------------------------------------

  // items: [{ id, label, page (an element) }]. onSelect(id): the user chose a tab. setItems with the
  // same ids and labels changes nothing (the pages stay the ones that are there); otherwise the
  // selected tab stays selected if it is still there, else the first one is.
  function tabs({ items, selected, onSelect }) {
    const list = h("div", { class: "tabs", role: "tablist" });
    const panels = h("div");
    const el = h("div", null, list, panels);
    let entries = [];

    function select(id) {
      if (!entries.some((e) => e.id === id)) return;
      selected = id;
      for (const e of entries) {
        e.button.setAttribute("aria-selected", String(e.id === id));
        e.button.tabIndex = e.id === id ? 0 : -1;
        e.panel.hidden = e.id !== id;
      }
    }

    function choose(id) {
      if (id === selected) return;
      select(id);
      onSelect(id);
    }

    function onKey(event) {
      const at = entries.findIndex((e) => e.button === event.currentTarget);
      const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: -1 }[event.key];
      if (to === undefined) return;
      event.preventDefault();
      const entry = entries[(to + entries.length) % entries.length];
      entry.button.focus();
      choose(entry.id);
    }

    function setItems(next) {
      const key = (all) => JSON.stringify(all.map((i) => [i.id, i.label]));
      if (key(next) === key(entries)) return;
      const focused = entries.some((e) => e.button === document.activeElement);
      entries = next.map(({ id, label, page }) => {
        const name = "kit-tab-" + (++uid);
        const button = h("button", { class: "tab", type: "button", role: "tab", id: name, text: label,
          "aria-controls": name + "-page", on: { click: () => choose(id), keydown: onKey } });
        return { id, label, button,
                 panel: h("div", { role: "tabpanel", id: name + "-page", "aria-labelledby": name }, page) };
      });
      list.replaceChildren(...entries.map((e) => e.button));
      panels.replaceChildren(...entries.map((e) => e.panel));
      if (!entries.length) return;
      select(entries.some((e) => e.id === selected) ? selected : entries[0].id);
      if (focused) entries.find((e) => e.id === selected).button.focus();
    }

    setItems(items);
    return { el, select, setItems };
  }

  // --- status line, log ---------------------------------------------------------------------------

  function statusLine() {
    const dot = h("span", { class: "dot", "aria-hidden": "true" });
    const words = h("span");
    return {
      el: h("div", { class: "status-line", role: "status" }, dot, words),
      set({ state, text }) {
        if (!STATES.includes(state)) throw new TypeError("unknown state '" + state + "'");
        dot.className = "dot dot-" + state;
        if (words.textContent !== text) words.textContent = text; // said aloud only when it changes
      },
    };
  }

  // The last lines of a log. load(n) -> up to n lines. refresh() can be called at any time: while
  // the user is reading older lines, only the button shows newer ones (and goes to the end).
  function logView({ load, lines = 200 }) {
    const pre = h("pre", { class: "log", tabindex: "0", "aria-label": "Log" });
    const msg = note();
    let shown = null;

    async function show(force) {
      const atEnd = () => pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
      if (!force && !atEnd()) return;
      let text;
      try {
        text = (await load(lines)).join("\n");
      } catch (e) {
        if (force || shown === null) setNote(msg, "Can't read the log: " + e.message, "error");
        return;
      }
      if (msg.textContent) setNote(msg, "");
      if (!force && (text === shown || !atEnd())) return;
      if (text !== shown) {
        shown = text;
        pre.textContent = text || "Nothing logged yet.";
        pre.classList.toggle("muted", !text);
      }
      pre.scrollTop = pre.scrollHeight;
    }

    const button = h("button", { class: "btn", type: "button", text: "Refresh", on: { click: () => show(true) } });
    return {
      el: h("section", { class: "group" }, h("div", { class: "log-head" }, h("h2", { text: "Log" }), button), msg, pre),
      refresh: () => show(false),
    };
  }

  // --- pictures -------------------------------------------------------------------------------------

  // A picture chosen by the user: a preview, Choose…, Clear, and the ones used before.
  //   getValue() -> the path now, "" for none; getRecent() -> paths, newest first
  //   url(path) -> an object URL to show it with (the picker revokes it when it is done with it)
  //   onUpload(file) -> the path it is kept at, which is then picked: onPick(path)
  //   onPick(path), onClear(): save it; an error of theirs, or of onUpload, is shown in the row
  // update() shows what getValue and getRecent say now.
  function picturePicker({ title, accept, getValue, getRecent, url, onPick, onUpload, onClear, shown = 6 }) {
    const pictures = new Map(); // path -> a promise of its URL, "" when it can't be shown
    const thumbs = new Map();   // path -> its button
    let working = false;        // a picture is on its way to Konfusion
    let disabled = false;
    let error = "";
    let said = "";              // the error in the row's note

    const input = h("input", { type: "file", accept, hidden: true });
    const choose = h("button", { class: "btn", type: "button", text: "Choose…", "aria-label": title + ": choose a picture" });
    const clear = h("button", { class: "btn", type: "button", text: "Clear", "aria-label": title + ": clear" });
    const head = row({ title, controls: [clear, choose, input] });
    const preview = h("img", { alt: "", hidden: true });
    const strip = h("div", { class: "picture-recent", role: "group", "aria-label": "Used before", hidden: true });
    const el = h("div", { class: "picture" }, head.el, h("div", { class: "picture-preview" }, preview), strip);

    const fileName = (path) => path.split(/[\\/]/).pop();

    function picture(path) {
      if (!pictures.has(path)) {
        const made = Promise.resolve(path).then(url).catch(() => {
          if (pictures.get(path) === made) pictures.delete(path); // asked for again at the next update
          return "";
        });
        pictures.set(path, made);
      }
      return pictures.get(path);
    }

    async function show(img, path) {
      img.dataset.path = path;
      const src = path ? await picture(path) : "";
      if (img.dataset.path !== path) return; // another one was chosen meanwhile
      img.hidden = !src;
      if (!src) img.removeAttribute("src");
      else if (img.src !== src) img.src = src;
    }

    function thumb(path) {
      if (!thumbs.has(path)) {
        thumbs.set(path, h("button", { type: "button", title: fileName(path),
          on: { click: () => attempt(() => onPick(path)) } }, h("img", { alt: fileName(path) })));
      }
      return thumbs.get(path);
    }

    function update() {
      const value = getValue() || "";
      const paths = [...new Set(getRecent() || [])].slice(0, shown);
      show(preview, value);
      const buttons = paths.map(thumb);
      if (buttons.length !== strip.children.length || buttons.some((b, i) => b !== strip.children[i])) {
        refill(strip, buttons);
      }
      buttons.forEach((b, i) => {
        b.setAttribute("aria-pressed", String(paths[i] === value));
        b.disabled = working || disabled;
        show(b.children[0], paths[i]);
      });
      strip.hidden = paths.length <= 1;
      choose.disabled = working || disabled;
      clear.disabled = working || disabled || !value;
      head.setSubtitle(working ? "One moment…" : value ? fileName(value) : "None");
      if (error !== said) head.setNote(said = error, "error");
      for (const path of thumbs.keys()) if (!paths.includes(path)) thumbs.delete(path);
      for (const [path, made] of pictures) {
        if (path === value || paths.includes(path)) continue;
        pictures.delete(path);
        made.then((u) => { if (u) URL.revokeObjectURL(u); });
      }
    }

    async function attempt(work, what = "") {
      error = "";
      update();
      try {
        await work();
      } catch (e) {
        error = what + e.message;
      }
      working = false;
      update();
    }

    choose.addEventListener("click", () => input.click());
    clear.addEventListener("click", () => attempt(onClear));
    input.addEventListener("change", () => {
      const file = input.files[0];
      input.value = ""; // so that the same file can be chosen again
      if (!file) return;
      working = true;
      attempt(async () => onPick(await onUpload(file)), "Could not use " + file.name + ": ");
    });
    update();
    return { el, update, setDisabled(b) { disabled = !!b; update(); } };
  }

  return { h, note, setNote, control, row, settingRow, group, tabs, statusLine, logView, picturePicker, recent, colour };
})();

if (typeof module !== "undefined") module.exports = Kit;
