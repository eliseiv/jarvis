// Jarvis Bridge: выполняет команды Джарвиса в Chrome. Связь только с 127.0.0.1 и только с токеном.
importScripts("config.js");  // создаёт Джарвис: const JARVIS = {port, token}

let ws = null;

function connect() {
  if (ws && ws.readyState <= 1) return;
  ws = new WebSocket(`ws://127.0.0.1:${JARVIS.port}/?token=${JARVIS.token}`);
  ws.onmessage = async (event) => {
    const msg = JSON.parse(event.data);
    if (!msg.id) return;
    let result = null, error = null;
    try { result = await handle(msg.cmd, msg.args || {}); }
    catch (e) { error = String((e && e.message) || e); }
    ws.send(JSON.stringify({ id: msg.id, result, error }));
  };
  ws.onclose = () => { ws = null; setTimeout(connect, 3000); };
  ws.onerror = () => {};
}

// Сервис-воркер MV3 засыпает без активности: держим связь пингами и будильником
setInterval(() => { if (ws && ws.readyState === 1) ws.send('{"ping":1}'); }, 20000);
chrome.alarms.create("jarvis-keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new Error("Нет активной вкладки");
  return tab;
}

async function tabOf(args) {
  return args.tabId ? chrome.tabs.get(args.tabId) : activeTab();
}

async function waitLoaded(tabId, ms = 10000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const t = await chrome.tabs.get(tabId);
    if (t.status === "complete") return;
    await new Promise(r => setTimeout(r, 150));
  }
}

async function inPage(tabId, op, args = {}) {
  let res;
  try {
    [res] = await chrome.scripting.executeScript({ target: { tabId }, func: pageOp, args: [op, args], world: "ISOLATED" });
  } catch (e) {
    if (/Cannot access|cannot be scripted|chrome:\/\/|about:/.test(String(e)))
      throw new Error("Это служебная или пустая вкладка Chrome — на ней я ничего не вижу. Откройте сайт.");
    throw e;
  }
  if (!res) throw new Error("Страница не ответила (возможно, это служебная страница Chrome)");
  if (res.result && res.result.__error) throw new Error(res.result.__error);
  return res.result;
}

async function handle(cmd, args) {
  switch (cmd) {
    case "tabs": {
      const tabs = await chrome.tabs.query({});
      return tabs.map(t => ({ id: t.id, windowId: t.windowId, title: t.title, url: t.url, active: t.active }));
    }
    case "activate": {
      const t = await chrome.tabs.update(args.tabId, { active: true });
      await chrome.windows.update(t.windowId, { focused: true });
      return { title: t.title, url: t.url };
    }
    case "open": {
      const t = args.newTab === false
        ? await chrome.tabs.update((await activeTab()).id, { url: args.url })
        : await chrome.tabs.create({ url: args.url, active: true });
      await chrome.windows.update(t.windowId, { focused: true });
      await waitLoaded(t.id);
      const done = await chrome.tabs.get(t.id);
      return { tabId: t.id, title: done.title, url: done.url };
    }
    case "back": {
      const t = await tabOf(args);
      await chrome.tabs.goBack(t.id);
      await waitLoaded(t.id);
      return "ok";
    }
    case "reload": {
      const t = await tabOf(args);
      await chrome.tabs.reload(t.id);
      await waitLoaded(t.id);
      return "ok";
    }
    case "close": {
      await chrome.tabs.remove((await tabOf(args)).id);
      return "ok";
    }
    case "snapshot": {
      const t = await tabOf(args);
      await waitLoaded(t.id, 5000);
      return { tabId: t.id, ...(await inPage(t.id, "snapshot", { max: args.max || 250 })) };
    }
    case "describe": return inPage((await tabOf(args)).id, "describe", { id: args.id });
    case "click": {
      const t = await tabOf(args);
      const r = await inPage(t.id, "click", { id: args.id });
      await new Promise(r => setTimeout(r, 400));
      await waitLoaded(t.id, 8000);
      return r;
    }
    case "type": return inPage((await tabOf(args)).id, "type", { id: args.id, text: args.text, submit: !!args.submit, clear: !!args.clear });
    case "select": return inPage((await tabOf(args)).id, "select", { id: args.id, option: args.option });
    case "scroll": return inPage((await tabOf(args)).id, "scroll", { direction: args.direction || "down" });
    case "text": return inPage((await tabOf(args)).id, "text", { max: args.max || 6000 });
    case "screenshot": {
      const t = await tabOf(args);
      if (!t.active) await chrome.tabs.update(t.id, { active: true });
      await chrome.windows.update(t.windowId, { focused: true });
      await new Promise(r => setTimeout(r, 250));
      return chrome.tabs.captureVisibleTab(t.windowId, { format: "jpeg", quality: 70 });
    }
    default: throw new Error("Неизвестная команда " + cmd);
  }
}

// ---- Выполняется внутри страницы ----

function pageOp(op, a) {
  // Chrome передаёт на страницу только эту функцию — все помощники внутри неё
  function pageSnapshot(max) {
    const SEL = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],' +
      '[role=menuitem],[role=menuitemcheckbox],[role=option],[role=checkbox],[role=radio],[role=switch],[role=treeitem],' +
      '[role=combobox],[role=textbox],[role=searchbox],[contenteditable=true],[onclick]';
    const docs = [document];
    for (const f of document.querySelectorAll("iframe")) {
      try { if (f.contentDocument) docs.push(f.contentDocument); } catch (e) {}
    }
    for (const d of docs) d.querySelectorAll("[data-jarvis-id]").forEach(e => e.removeAttribute("data-jarvis-id"));
    const clean = s => (s || "").replace(/\s+/g, " ").trim();
    const items = [];
    let n = 0;
    const vh = window.innerHeight;
    for (const d of docs) {
      for (const el of d.querySelectorAll(SEL)) {
        if (n >= max) break;
        const r = el.getBoundingClientRect();
        const st = d.defaultView.getComputedStyle(el);
        if (r.width < 2 || r.height < 2 || st.visibility === "hidden" || st.display === "none" || st.opacity === "0") continue;
        if (el.closest("[aria-hidden=true]")) continue;
        const tag = el.tagName.toLowerCase();
        const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "select" ? "select" :
          tag === "textarea" ? "textarea" : tag === "input" ? "input:" + (el.type || "text") : tag);
        const isField = /^(input|textarea|select)/.test(role) || /combobox|textbox|searchbox/.test(role);
        const forLabel = () => {
          if (el.labels && el.labels.length) return clean(el.labels[0].innerText);
          const lab = el.id && d.querySelector(`label[for="${CSS.escape(el.id)}"]`);
          return lab ? clean(lab.innerText) : "";
        };
        // У поля подпись — его название, а не введённое значение (значение показываем отдельно)
        let label = isField
          ? clean(el.getAttribute("aria-label")) || forLabel() || clean(el.getAttribute("placeholder")) ||
            clean(el.getAttribute("title")) || clean(el.getAttribute("name")) ||
            (tag === "select" ? "список: " + [...el.options].map(o => clean(o.text)).join(" / ") : "")
          : clean(el.getAttribute("aria-label")) || clean(el.innerText) || clean(el.value) ||
            clean(el.getAttribute("title")) || clean((el.querySelector("img[alt]") || {}).alt);
        label = label.slice(0, 80);
        const flags = [];
        if (el.getAttribute("aria-selected") === "true" || el.getAttribute("aria-current")) flags.push("выбрано");
        if (el.checked) flags.push("отмечено");
        if (el.disabled || el.getAttribute("aria-disabled") === "true") flags.push("недоступно");
        if (r.bottom < 0 || r.top > vh) flags.push("вне экрана");
        if (isField && el.value) flags.push(`значение="${clean(tag === "select" ? el.options[el.selectedIndex]?.text : el.value).slice(0, 40)}"`);
        if (!label && !isField) continue;
        n += 1;
        el.setAttribute("data-jarvis-id", String(n));
        items.push(`[${n}] ${role} "${label}"${flags.length ? " (" + flags.join(", ") + ")" : ""}`);
      }
    }
    const heads = [...document.querySelectorAll("h1,h2,h3")].filter(h => !h.checkVisibility || h.checkVisibility()).map(h => clean(h.innerText)).filter(Boolean).slice(0, 15);
    return {
      title: document.title, url: location.href,
      headings: heads,
      text: clean(document.body ? document.body.innerText : "").slice(0, 1500),
      elements: items,
    };
  }

  function findEl(id) {
    const q = `[data-jarvis-id="${id}"]`;
    let el = document.querySelector(q);
    if (!el) for (const f of document.querySelectorAll("iframe")) {
      try { el = f.contentDocument && f.contentDocument.querySelector(q); } catch (e) {}
      if (el) break;
    }
    return el;
  }

  function describeEl(id) {
    const el = findEl(id);
    if (!el) return { __error: `Элемент ${id} не найден — страница изменилась, сделайте снимок заново` };
    const clean = s => (s || "").replace(/\s+/g, " ").trim();
    const form = el.closest("form");
    return {
      tag: el.tagName.toLowerCase(), type: el.type || "", role: el.getAttribute("role") || "",
      label: (clean(el.getAttribute("aria-label")) || clean(el.innerText) || clean(el.value) || clean(el.title)).slice(0, 120),
      href: el.href || "", inForm: !!form, formAction: form ? (form.action || "") : "",
    };
  }

  function clickEl(id) {
    const el = findEl(id);
    if (!el) return { __error: `Элемент ${id} не найден — страница изменилась, сделайте снимок заново` };
    el.scrollIntoView({ block: "center", inline: "center" });
    const r = el.getBoundingClientRect();
    const o = { bubbles: true, cancelable: true, composed: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 0 };
    el.dispatchEvent(new PointerEvent("pointerdown", o));
    el.dispatchEvent(new MouseEvent("mousedown", o));
    if (el.focus) el.focus();
    el.dispatchEvent(new PointerEvent("pointerup", o));
    el.dispatchEvent(new MouseEvent("mouseup", o));
    el.click();
    return "ok";
  }

  function typeEl(id, text, submit, clear) {
    const el = findEl(id);
    if (!el) return { __error: `Элемент ${id} не найден — страница изменилась, сделайте снимок заново` };
    el.scrollIntoView({ block: "center" });
    el.focus();
    if (el.isContentEditable) {
      if (clear) document.execCommand("selectAll", false, null);
      document.execCommand("insertText", false, text);
    } else {
      // «родной» сеттер — чтобы React/Vue заметили изменение
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
      setter.call(el, clear ? text : (el.value || "") + text);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (submit) {
      const k = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true };
      el.dispatchEvent(new KeyboardEvent("keydown", k));
      el.dispatchEvent(new KeyboardEvent("keypress", k));
      el.dispatchEvent(new KeyboardEvent("keyup", k));
      const form = el.closest("form");
      if (form && form.requestSubmit) form.requestSubmit();
    }
    return "ok";
  }

  function selectEl(id, option) {
    const el = findEl(id);
    if (!el) return { __error: `Элемент ${id} не найден — страница изменилась, сделайте снимок заново` };
    if (el.tagName !== "SELECT") return { __error: "Это не выпадающий список: кликните по нему и выберите вариант из снимка" };
    const want = option.toLowerCase();
    const opt = [...el.options].find(o => o.text.trim().toLowerCase() === want) ||
                [...el.options].find(o => o.text.toLowerCase().includes(want) || o.value.toLowerCase() === want);
    if (!opt) return { __error: "Нет варианта. Есть: " + [...el.options].map(o => o.text.trim()).join(", ").slice(0, 400) };
    el.value = opt.value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return opt.text.trim();
  }

  function scrollPage(direction) {
    const dy = { down: 0.8, up: -0.8, bottom: 1e6, top: -1e6 }[direction] ?? 0.8;
    window.scrollBy({ top: Math.abs(dy) > 10 ? dy : dy * window.innerHeight, behavior: "instant" });
    return { scrollY: Math.round(window.scrollY), height: document.documentElement.scrollHeight };
  }

  function pageText(max) {
    return { title: document.title, url: location.href,
             text: (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").slice(0, max) };
  }
  const ops = { snapshot: () => pageSnapshot(a.max), describe: () => describeEl(a.id),
    click: () => clickEl(a.id), type: () => typeEl(a.id, a.text, a.submit, a.clear),
    select: () => selectEl(a.id, a.option), scroll: () => scrollPage(a.direction), text: () => pageText(a.max) };
  try { return ops[op](); } catch (e) { return { __error: String((e && e.message) || e) }; }
}
