/* app/static/js/assistant_widget.js
   Enhanced assistant enhancer with safe reopen behaviour and per-role handling.

   Behavior summary:
   - Single-instance guard
   - Enhances an existing assistant panel/feed/input if present
   - If the panel has been removed/closed, we inject a small floating launcher
     to reopen a lightweight assistant panel (so users can still reopen).
   - Sends `role` (patient | doctor) to the assistant API as a query param.
   - Does not modify server-side behavior; purely frontend UI layer.
*/

(() => {
  if (window.__AIW_INITED__) return;
  window.__AIW_INITED__ = true;

  // ---- Config ---------------------------------------------------------------
  const BASE_API = "/assistant/api/message";
  const API = (role) => `${BASE_API}${role ? `?role=${encodeURIComponent(role)}` : ""}`;

  // Selectors we try to enhance (your templates may vary)
  const SELECTORS = {
    panel: [
      "#assistant-panel",
      ".assistant-panel",
      "[data-assistant-panel]",
      ".chat-assistant-panel",
      ".ai-assistant-panel"
    ],
    feed: [
      "#assistant-feed",
      ".assistant-feed",
      "[data-assistant-feed]",
      ".aiw-feed"
    ],
    input: [
      "#assistant-input",
      ".assistant-input",
      "[data-assistant-input]"
    ],
    form: [
      "#assistant-form",
      ".assistant-form",
      "[data-assistant-form]"
    ],
    launcher: [
      "#assistant-launcher",
      ".assistant-launcher",
      "[data-assistant-launcher]"
    ],
    closeButtons: [
      ".assistant-close",
      ".ai-close",
      ".panel-close",
      ".close",
      "button[aria-label='Close']",
      "button[data-close]",
      ".btn-close"
    ]
  };

  const qAny = (list) => {
    for (const s of list) {
      const el = document.querySelector(s);
      if (el) return el;
    }
    return null;
  };

  // Role detection from path: prefer explicit '/dashboard/patient' or '/dashboard/doctor'
  const path = (window.location && window.location.pathname) ? window.location.pathname : "";
  let role = null;
  if (path.includes("/dashboard/patient")) role = "patient";
  else if (path.includes("/dashboard/doctor")) role = "doctor";
  // If page has a body data-role attribute you could use it as fallback:
  const bodyRole = document.body && document.body.dataset && document.body.dataset.role;
  if (!role && bodyRole) role = bodyRole;

  // ---- DOM references (may be null)
  let panelEl = qAny(SELECTORS.panel);
  let feedEl = qAny(SELECTORS.feed);
  let inputEl = qAny(SELECTORS.input);
  let formEl = qAny(SELECTORS.form);
  const existingLauncher = qAny(SELECTORS.launcher);

  // Utility: create an element with classes & optional attrs
  const el = (tag, className, attrs) => {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (attrs) {
      for (const k of Object.keys(attrs)) {
        if (k === "text") e.textContent = attrs[k];
        else e.setAttribute(k, attrs[k]);
      }
    }
    return e;
  };

  // ---- Message rendering helpers -------------------------------------------
  const appendAssistantMsgTo = (feed, html) => {
    const wrap = el("div", "aiw-msg assistant");
    wrap.innerHTML = html;
    feed.appendChild(wrap);
    feed.scrollTop = feed.scrollHeight;
  };
  const appendUserMsgTo = (feed, text) => {
    const wrap = el("div", "aiw-msg user");
    wrap.textContent = text;
    feed.appendChild(wrap);
    feed.scrollTop = feed.scrollHeight;
  };

  // Render doctor dropdown + calendar UI inside a feed element
  const renderDoctorDropdownTo = (feed, doctors = []) => {
    const box = el("div", "aiw-box");
    box.innerHTML = `<div class="aiw-box-title">Pick a doctor:</div>`;
    const row = el("div", "aiw-input-row");
    const sel = el("select", "aiw-select");
    sel.innerHTML = `<option value="">Select a doctor</option>`;
    doctors.forEach(d => {
      const opt = el("option");
      const name = d.name || `Doctor #${d.id}`;
      const spec = d.specialization || "—";
      const yrs = (d.years_experience != null) ? ` • ${d.years_experience} yrs` : "";
      opt.value = d.id;
      opt.textContent = `${name} (id:${d.id}) — ${spec}${yrs}`;
      sel.appendChild(opt);
    });
    const btn = el("button", "aiw-btn aiw-btn-primary");
    btn.type = "button";
    btn.textContent = "Book with selected doctor";
    btn.addEventListener("click", () => {
      const v = sel.value;
      if (!v) return;
      // send through same messaging pipeline
      sendMessageTo(feed._aiw_input_ref || null, feed, `book with doctor ${v}`);
    });
    row.appendChild(sel);
    row.appendChild(btn);
    box.appendChild(row);
    feed.appendChild(box);
    feed.scrollTop = feed.scrollHeight;
  };

  const renderCalendarTo = (feed) => {
    const box = el("div", "aiw-box");
    box.innerHTML = `<div class="aiw-box-title">Pick a date/time to proceed:</div>`;
    const row = el("div", "aiw-input-row");
    const dateI = el("input", "aiw-input aiw-input-date", { type: "date" });
    const timeI = el("input", "aiw-input aiw-input-date", { type: "time" });
    const btn = el("button", "aiw-btn aiw-btn-primary");
    btn.type = "button";
    btn.textContent = "Confirm";
    btn.addEventListener("click", () => {
      const d = dateI.value;
      const t = timeI.value;
      if (!d || !t) return;
      sendMessageTo(feed._aiw_input_ref || null, feed, `yes (preferred ${d} ${t})`);
    });
    row.appendChild(dateI);
    row.appendChild(timeI);
    row.appendChild(btn);
    box.appendChild(row);
    feed.appendChild(box);
    feed.scrollTop = feed.scrollHeight;
  };

  // Action handler (from backend)
  const handleActionOn = (feed, action) => {
    if (!action) return;
    if (action.type === "doctor_list" || action.doctors) {
      renderDoctorDropdownTo(feed, action.doctors || []);
    }
    if (action.type === "booking_prompt" || action.calendar) {
      renderCalendarTo(feed);
    }
  };

  // ---- Network send -------------------------------------------------------
  // inputElOrNull: optional input element to clear after send; feed is where to append
  async function sendMessageTo(inputElOrNull, feed, text) {
    if (!feed) return;
    appendUserMsgTo(feed, text);

    const typing = el("div", "aiw-msg assistant");
    typing.textContent = "…";
    feed.appendChild(typing);
    feed.scrollTop = feed.scrollHeight;

    try {
      const url = API(role);
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text })
      });
      let data = null;
      try { data = await res.json(); } catch (e) { /* ignore */ }

      typing.remove();
      if (!res.ok || !data || data.ok === false) {
        appendAssistantMsgTo(feed, "Sorry, something went wrong. Please try again.");
        return;
      }
      appendAssistantMsgTo(feed, data.reply || "");
      handleActionOn(feed, data.action || {});
      if (inputElOrNull) inputElOrNull.value = "";
    } catch (e) {
      typing.remove();
      appendAssistantMsgTo(feed, "Sorry, something went wrong. Please try again.");
    }
  }

  // ---- Enhance existing panel (if present) -------------------------------
  function enhancePanel(panel, feed, input, form) {
    if (!panel || !feed) return;
    // attach close handlers to remove the panel entirely when closed
    attachCloseHandlers(panel);

    // store pointer so injected UI widgets can reference input
    feed._aiw_input_ref = input;

    // wire form submit if present
    if (form && input) {
      // prevent double binding
      if (!form.__aiw_enhanced__) {
        form.__aiw_enhanced__ = true;
        form.addEventListener("submit", (ev) => {
          ev.preventDefault();
          const text = (input.value || "").trim();
          if (!text) return;
          sendMessageTo(input, feed, text);
        });
      }
    }
    // ensure feed exists scrollable styling (non-invasive)
    feed.style.maxHeight = feed.style.maxHeight || "60vh";
    feed.style.overflowY = feed.style.overflowY || "auto";
  }

  // Close/remove handlers: remove panel element entirely (so we don't leave ghost)
  function attachCloseHandlers(panel) {
    if (!panel) return;
    // find candidate buttons inside panel
    const closeSelectors = SELECTORS.closeButtons.join(",");
    let buttons = Array.from(panel.querySelectorAll(closeSelectors));
    if (buttons.length === 0) {
      // fallback: find nodes with text 'x' or 'close'
      buttons = Array.from(panel.querySelectorAll("button, a, span")).filter(el => {
        const t = (el.textContent || "").trim().toLowerCase();
        return t === "x" || t === "×" || t === "close";
      });
    }
    buttons.forEach(btn => {
      if (btn.__aiw_close_bound__) return;
      btn.__aiw_close_bound__ = true;
      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        // remove panel node so no residue left
        try { panel.remove(); }
        catch (e) { panel.style.display = "none"; }
        // keep launcher so user can reopen (if we injected launcher)
      });
    });
  }

  // ---- If we found an existing panel, enhance it, else provide launcher
  if (panelEl && feedEl) {
    enhancePanel(panelEl, feedEl, inputEl, formEl);
  } else {
    console.debug("[assistant_widget] No existing panel found — will inject launcher.");
    // create a floating launcher so users can open assistant even after closing
    createFloatingLauncher();
  }

  // Observe for dynamic insertion of the panel (some templates create it later)
  (() => {
    if (window.__AIW_PANEL_OBS__) return;
    window.__AIW_PANEL_OBS__ = true;
    const mo = new MutationObserver((muts) => {
      for (const m of muts) {
        for (const n of m.addedNodes) {
          if (!(n instanceof HTMLElement)) continue;
          // match panel selectors
          for (const sel of SELECTORS.panel) {
            let p = null;
            if (n.matches && n.matches(sel)) p = n;
            else p = n.querySelector && n.querySelector(sel);
            if (p) {
              // update refs and enhance
              panelEl = p;
              feedEl = qAny(SELECTORS.feed) || feedEl;
              inputEl = qAny(SELECTORS.input) || inputEl;
              formEl = qAny(SELECTORS.form) || formEl;
              enhancePanel(panelEl, feedEl, inputEl, formEl);
              return;
            }
          }
        }
      }
    });
    mo.observe(document.documentElement || document.body, { childList: true, subtree: true });
  })();

  // ---- Floating launcher + lightweight panel (client-side) ---------------
  // This is only used when no server-rendered panel exists on the page.
  // It is unobtrusive and stacked above other content.
  function createFloatingLauncher() {
    // do not add if a real launcher exists
    if (existingLauncher) return;

    // launcher button
    const launcherBtn = el("button", "aiw-floating-launcher");
    launcherBtn.title = "Open AI assistant";
    launcherBtn.type = "button";
    // small SVG smiley
    launcherBtn.innerHTML = `
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
        <circle cx="12" cy="12" r="12" fill="#3AB0FF"></circle>
        <path d="M7 10.5C7 11.3284 7.67157 12 8.5 12C9.32843 12 10 11.3284 10 10.5C10 9.67157 9.32843 9 8.5 9C7.67157 9 7 9.67157 7 10.5Z" fill="#fff"/>
        <path d="M14 10.5C14 11.3284 14.6716 12 15.5 12C16.3284 12 17 11.3284 17 10.5C17 9.67157 16.3284 9 15.5 9C14.6716 9 14 9.67157 14 10.5Z" fill="#fff"/>
        <path d="M7 15.5C8.33333 17 10.6667 17 12 17C13.3333 17 15.6667 17 17 15.5" stroke="#fff" stroke-width="0.9" stroke-linecap="round"/>
      </svg>
    `;
    // minimal CSS (scoped inline so no external CSS change)
    const styleId = "aiw-inline-styles";
    if (!document.getElementById(styleId)) {
      const s = document.createElement("style");
      s.id = styleId;
      s.textContent = `
        .aiw-floating-launcher{
          position:fixed;
          right:22px;
          bottom:18px;
          width:56px;
          height:56px;
          border-radius:999px;
          box-shadow:0 8px 18px rgba(0,0,0,0.18);
          border:none;
          cursor:pointer;
          z-index:99999;
          display:flex;
          align-items:center;
          justify-content:center;
          background:linear-gradient(135deg,#36b5ff,#5b6cff);
          color:#fff;
          transition:transform .12s ease;
        }
        .aiw-floating-launcher:active{ transform: translateY(1px) scale(.995); }
        .aiw-panel {
          position:fixed;
          right:22px;
          bottom:86px;
          width:360px;
          max-width:92vw;
          height:520px;
          max-height:86vh;
          background:#fff;
          border-radius:12px;
          box-shadow:0 18px 40px rgba(17,24,39,0.15);
          z-index:99999;
          display:flex;
          flex-direction:column;
          overflow:hidden;
        }
        .aiw-panel-header{ padding:12px 14px; border-bottom:1px solid #f1f4fb; display:flex; align-items:center; justify-content:space-between; }
        .aiw-panel-title{ font-weight:600; }
        .aiw-panel-feed{ padding:12px; overflow:auto; flex:1; background:#fafbff; }
        .aiw-panel-input{ padding:10px; border-top:1px solid #f1f4fb; display:flex; gap:8px; align-items:center; }
        .aiw-input{ flex:1; padding:10px 12px; border-radius:8px; border:1px solid #e6ecf8; outline:none; }
        .aiw-send{ padding:8px 12px; border-radius:8px; border:none; background:linear-gradient(135deg,#5b6cff,#00c2ff); color:#fff; cursor:pointer; }
        .aiw-msg{ border-radius:12px; padding:10px 12px; margin:8px 0; white-space:pre-wrap; }
        .aiw-msg.user{ background:#eef2ff; margin-left:auto; max-width:86%; }
        .aiw-msg.assistant{ background:#fff; border:1px solid #eef2fb; max-width:92%; }
        .aiw-box{ border:1px dashed #d9e0ef; border-radius:10px; padding:8px; margin:10px 0; background:#fff; }
        .aiw-box-title{ font-weight:600; margin-bottom:8px; }
      `;
      document.head.appendChild(s);
    }

    document.body.appendChild(launcherBtn);

    // build panel on demand
    let panel = null;
    const openPanel = () => {
      if (panel) return;
      panel = el("div", "aiw-panel");
      const header = el("div", "aiw-panel-header");
      const title = el("div", "aiw-panel-title", { text: "AI Assistant" });
      const close = el("button", "aiw-close");
      close.type = "button";
      close.innerHTML = "✕";
      close.style.border = "none";
      close.style.background = "transparent";
      close.style.cursor = "pointer";
      close.addEventListener("click", () => {
        try { panel.remove(); panel = null; }
        catch (e) { panel.style.display = "none"; panel = null; }
        // keep launcher so user can reopen
      });

      header.appendChild(title);
      header.appendChild(close);
      panel.appendChild(header);

      const feed = el("div", "aiw-panel-feed");
      panel.appendChild(feed);

      const inputRow = el("div", "aiw-panel-input");
      const input = el("input", "aiw-input", { type: "text", placeholder: "Ask the assistant..." });
      const send = el("button", "aiw-send", { text: "Send", type: "button" });
      inputRow.appendChild(input);
      inputRow.appendChild(send);
      panel.appendChild(inputRow);

      // store reference so renderers can call send
      feed._aiw_input_ref = input;

      // wire send
      send.addEventListener("click", () => {
        const txt = input.value.trim();
        if (!txt) return;
        sendMessageTo(input, feed, txt);
      });
      // enter key
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && !ev.shiftKey) {
          ev.preventDefault();
          send.click();
        }
      });

      // initial greeting (quick)
      appendAssistantMsgTo(feed, "Hi — I can help with booking appointments, prescriptions and quick info. Try: \"book appointment\" or \"show my prescriptions\".");

      document.body.appendChild(panel);
    };

    launcherBtn.addEventListener("click", () => {
      openPanel();
    });
  }

  // ---- small safety: when a server-rendered panel is present but a user closed it,
  // the launcher will be injected so they can reopen. We already observe DOM for panels.
  // Done.

  console.debug("[assistant_widget] initialized for role:", role || "unknown");
})();
