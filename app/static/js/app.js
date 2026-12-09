// Timers display server-computed remaining seconds; the server stays the source of truth.
// Elements: <span class="js-timer" data-remaining="3540" data-status="running">.
(function () {
  "use strict";

  function fmt(s) {
    s = Math.max(0, Math.floor(s));
    const p = (n) => String(n).padStart(2, "0");
    return p(Math.floor(s / 3600)) + ":" + p(Math.floor((s % 3600) / 60)) + ":" + p(s % 60);
  }

  function initTimers(root) {
    root.querySelectorAll(".js-timer").forEach((el) => {
      el.dataset.loadedAt = String(performance.now());
    });
    tick();
  }

  function tick() {
    document.querySelectorAll(".js-timer").forEach((el) => {
      const base = Number(el.dataset.remaining);
      const elapsed = el.dataset.status === "running" ? (performance.now() - Number(el.dataset.loadedAt)) / 1000 : 0;
      const left = base - elapsed;
      el.textContent = fmt(left);
      const expired = left <= 0 && (el.dataset.status === "running" || el.dataset.status === "paused");
      el.classList.toggle("is-expired", expired);
      el.classList.toggle("is-paused", el.dataset.status === "paused");
      const wrap = el.closest(".js-timer-wrap");
      if (wrap) wrap.classList.toggle("is-expired-wrap", expired);
    });
  }

  // Polling: <div data-poll="/url?partial=1" data-poll-interval="5000"> swaps its innerHTML.
  function initPolling() {
    document.querySelectorAll("[data-poll]").forEach((el) => {
      const every = Number(el.dataset.pollInterval || 5000);
      setInterval(async () => {
        if (document.hidden) return;
        try {
          const res = await fetch(el.dataset.poll, { headers: { "X-Requested-With": "fetch" }, cache: "no-store" });
          if (res.redirected || res.status === 401) { window.location.reload(); return; }
          if (!res.ok) return;
          el.innerHTML = await res.text();
          initTimers(el);
        } catch (e) { /* network blip: keep last state, retry next tick */ }
      }, every);
    });
  }

  // Zeus messages badge: <body data-unread-url> + every <span data-unread-badge><span data-unread-count>.
  // One request a minute for all badges. Unlike initPolling, never reloads the page (a message being typed would be
  // lost): a redirect (session over) or an error just stops the polling until the next page load.
  function initUnread() {
    const url = document.body.dataset.unreadUrl;
    const badges = document.querySelectorAll("[data-unread-badge]");
    if (!url || !badges.length) return;
    const timer = setInterval(async () => {
      if (document.hidden) return;
      try {
        const res = await fetch(url, { headers: { "X-Requested-With": "fetch", Accept: "application/json" }, cache: "no-store" });
        if (res.redirected || !res.ok) { clearInterval(timer); return; }
        const count = Number((await res.json()).count) || 0;
        badges.forEach((el) => {
          el.querySelector("[data-unread-count]").textContent = String(count);
          el.hidden = count === 0;
        });
      } catch (e) { /* network blip: retry next minute */ }
    }, 60000);
  }

  // Start-test form: reload free workstations for the chosen room, gate the submit button.
  // Zeus roll call (zeus/session.html, form[data-call]): live count of the ticked rows; "Tous présents" ticks them all.
  // Without JS the rows still toggle (labels) and the count shows the saved value.
  function initCall() {
    document.querySelectorAll("form[data-call]").forEach((form) => {
      const boxes = () => [...form.querySelectorAll('input[name="present"]')];
      const count = form.querySelector("[data-call-count]");
      const update = () => { if (count) count.textContent = String(boxes().filter((b) => b.checked).length); };
      form.addEventListener("change", update);
      const all = form.querySelector("[data-call-all]");
      if (all) all.addEventListener("click", () => { boxes().forEach((b) => { b.checked = true; }); update(); });
    });
  }

  function initStartForm() {
    const form = document.getElementById("start-test-form");
    if (!form) return;
    const room = form.querySelector("[name=room_id]");
    const ws = form.querySelector("[name=workstation_id]");
    const btn = form.querySelector("button[type=submit]");
    const hint = form.querySelector(".js-ws-hint");
    const update = () => { btn.disabled = !(room.value && ws.value); };
    async function loadFree() {
      ws.innerHTML = '<option value="">—</option>';
      if (!room.value) { update(); return; }
      const res = await fetch(form.dataset.freeUrl.replace("/0/", "/" + room.value + "/"), { cache: "no-store" });
      const list = res.ok ? await res.json() : [];
      list.forEach((w) => ws.add(new Option(w.name, w.id)));
      hint.textContent = list.length ? list.length + " ordinateur(s) libre(s)" : "Aucun ordinateur disponible dans cette salle.";
      update();
    }
    room.addEventListener("change", loadFree);
    ws.addEventListener("change", update);
    loadFree();
  }

  // Confirmation for destructive buttons: <form data-confirm="Message">.
  document.addEventListener("submit", (e) => {
    const msg = (e.submitter && e.submitter.dataset.confirm) || e.target.dataset.confirm;
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Checkboxes that save on change: <input class="js-autosubmit"> inside its own form.
  document.addEventListener("change", (e) => {
    if (e.target.classList.contains("js-autosubmit")) e.target.form.requestSubmit();
  });

  // Copy to clipboard: <button class="js-copy" data-copy="text">. navigator.clipboard needs HTTPS or
  // localhost; the textarea fallback covers plain-HTTP access on the local network.
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) throw new Error("copy failed");
  }

  document.addEventListener("click", async (e) => {
    const btn = e.target.closest(".js-copy");
    if (!btn) return;
    // Local message on the candidate page; shared screen-reader region (base.html) in table rows.
    const status = btn.parentElement.querySelector(".js-copy-status") || document.getElementById("copy-status");
    const icon = btn.querySelector("i");
    try {
      await copyText(btn.dataset.copy);
      icon.className = "bi bi-clipboard-check";
      btn.classList.replace("btn-outline-primary", "btn-outline-success");
      if (status) status.textContent = "Copié dans le presse-papier.";
    } catch (err) {
      if (status) status.textContent = "Copie impossible : sélectionnez le texte manuellement.";
    }
    setTimeout(() => {
      icon.className = "bi bi-clipboard";
      btn.classList.replace("btn-outline-success", "btn-outline-primary");
      if (status) status.textContent = "";
    }, 2500);
  });

  // Side menu. Desktop: the header button collapses it to an icon rail, remembered in a cookie that
  // base.html reads (no flash on load). Mobile / tablet: a drawer above the bottom navigation.
  const desktop = window.matchMedia("(min-width: 992px)");

  document.addEventListener("click", (e) => {
    const sidebar = document.querySelector(".sidebar");
    if (!sidebar) return;
    const toggle = e.target.closest(".js-sidebar-toggle");
    const isOpen = sidebar.classList.contains("open");
    if (toggle && desktop.matches) setCollapsed(!document.body.classList.contains("sidebar-collapsed"));
    else if (toggle) setDrawer(sidebar, !isOpen); // header button or "Plus" opens / closes the drawer
    else if (isOpen && !e.target.closest(".sidebar")) setDrawer(sidebar, false); // tap outside closes it
  });

  function setDrawer(sidebar, open) {
    sidebar.classList.toggle("open", open);
    document.querySelectorAll(".js-sidebar-toggle").forEach((b) => b.setAttribute("aria-expanded", String(open)));
  }

  function setCollapsed(collapsed) {
    document.body.classList.toggle("sidebar-collapsed", collapsed);
    document.cookie = "sidebar=" + (collapsed ? "collapsed" : "expanded") + "; path=/; max-age=31536000; SameSite=Lax";
    syncRail();
  }

  // Rail: labels are visually hidden, so each icon gets a tooltip (Bootstrap, appended to body: not clipped).
  function syncRail() {
    const rail = desktop.matches && document.body.classList.contains("sidebar-collapsed");
    document.querySelectorAll(".js-sidebar-toggle.sidebar-toggle").forEach((b) => {
      if (desktop.matches) b.setAttribute("aria-expanded", String(!rail));
    });
    if (!window.bootstrap) return;
    document.querySelectorAll(".sidebar .nav-link").forEach((link) => {
      const label = link.querySelector(".nav-label");
      if (!label) return;
      const tip = bootstrap.Tooltip.getOrCreateInstance(link, { title: label.textContent.trim(), placement: "right",
                                                               trigger: "hover focus", container: "body" });
      if (rail) tip.enable();
      else { tip.hide(); tip.disable(); }
    });
  }
  desktop.addEventListener("change", syncRail);

  document.addEventListener("keydown", (e) => {
    const sidebar = document.querySelector(".sidebar.open");
    if (e.key === "Escape" && sidebar) setDrawer(sidebar, false);
  });

  // <select data-autosubmit>: submit its form on change (no inline handlers: blocked by the CSP).
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
  });

  // "Apply to all duplicates" select on the import preview.
  document.addEventListener("change", (e) => {
    if (e.target.matches(".js-apply-all") && e.target.value) {
      document.querySelectorAll(".js-dup-action").forEach((s) => { s.value = e.target.value; });
    }
  });

  // Student photo zoom: <a data-zoom href="photo"> opens it full size in a <dialog>; click or Esc closes.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[data-zoom]");
    if (!link) return;
    e.preventDefault();
    const dialog = document.createElement("dialog");
    dialog.className = "photo-zoom";
    const img = document.createElement("img");
    img.src = link.href;
    img.alt = (link.querySelector("img") || {}).alt || "Photo";
    const close = document.createElement("button");
    close.type = "button";
    close.className = "btn-close btn-close-white";
    close.setAttribute("aria-label", "Fermer");
    dialog.append(close, img);
    dialog.addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    dialog.showModal();
  });

  // Print pages (PDF export): <button data-print>, <body data-autoprint> opens the dialog once loaded.
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-print]")) window.print();
  });
  // [data-paginate]: its .pv-body spreads over as many sheets (copies of it) as needed, table rows included. A [data-keep]
  // block stays with what follows; [data-closing] ends the document and replaces the .pv-foot of its sheet.
  function paginate(first) {
    const body = first.querySelector(".pv-body");
    const blocks = [...body.children];
    const closing = blocks.pop();
    body.replaceChildren();
    const blank = first.cloneNode(true);
    let sheet = first;
    let target = body;
    const overflows = () => target.scrollHeight > target.clientHeight;
    const turn = () => {
      const carried = [];
      while (target.lastElementChild?.matches("[data-keep]")) {
        carried.unshift(target.lastElementChild);
        target.lastElementChild.remove();
      }
      const next = blank.cloneNode(true);
      sheet.after(next);
      sheet = next;
      target = sheet.querySelector(".pv-body");
      target.append(...carried);
    };
    const place = (block) => {
      target.append(block);
      if (overflows()) {
        block.remove();
        turn();
        target.append(block);
      }
    };
    blocks.forEach((block) => {
      if (!block.matches("table")) return place(block);
      const rows = [...block.tBodies[0].rows];
      block.tBodies[0].replaceChildren();
      let part = block;
      target.append(part);
      rows.forEach((row) => {
        part.tBodies[0].append(row);
        if (!overflows()) return;
        row.remove();
        const empty = block.cloneNode(false);
        empty.append(block.tHead.cloneNode(true), document.createElement("tbody"));
        if (!part.tBodies[0].rows.length) part.remove();
        turn();
        part = empty;
        target.append(part);
        part.tBodies[0].append(row);
      });
    });
    sheet.querySelector(".pv-foot").hidden = true;
    target.append(closing);
    if (overflows()) {
      closing.remove();
      sheet.querySelector(".pv-foot").hidden = false;
      turn();
      sheet.querySelector(".pv-foot").hidden = true;
      target.append(closing);
    }
    const sheets = document.querySelectorAll("[data-paginate]");
    sheets.forEach((s, i) => { s.querySelector(".pv-number").textContent = `Page ${i + 1} / ${sheets.length}`; });
  }

  window.addEventListener("load", () => {
    document.querySelectorAll("[data-paginate]").forEach(paginate);
    // One A4 sheet per [data-fit-page] whatever the comments' length: 281 mm high (297 - margins), 2% kept so no line
    // spills over. The width grows as the zoom shrinks: the text reflows on the full 194 mm, no side margins are left.
    const page = 281 * 96 / 25.4 * 0.98;
    document.querySelectorAll("[data-fit-page]").forEach((sheet) => {
      for (let zoom = 1; zoom > 0.4 && sheet.getBoundingClientRect().height > page; zoom -= 0.02) {
        sheet.style.zoom = zoom - 0.02;
        sheet.style.width = `${194 / (zoom - 0.02)}mm`;
      }
    });
    // Sheets added by paginate load their images after the page's load event: wait for them.
    if (document.body.hasAttribute("data-autoprint")) {
      Promise.all([...document.images].map((img) => img.decode().catch(() => {}))).then(() => window.print());
    }
  });

  // <input type="checkbox" data-check-all="selected"> ticks every input named "selected" of its form.
  document.addEventListener("change", (e) => {
    if (!e.target.matches("[data-check-all]")) return;
    e.target.form.querySelectorAll(`input[name="${e.target.dataset.checkAll}"]`).forEach((box) => {
      box.checked = e.target.checked;
    });
  });

  // Row filters (Zeus class page, student profile), on the [data-kind] items of a list or table #rows: an
  // <input data-filter-text="#rows"> keeps those whose data-search holds every typed word (accents ignored); a group
  // [data-filter="#rows"] of buttons [data-filter-kind="x"] keeps those of kind x ("" = all). Both combine; a
  // [data-filter-empty] element of #rows shows when nothing is left.
  const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  function applyFilters(target) {
    const rows = document.querySelector(target);
    if (!rows) return;
    const input = document.querySelector(`[data-filter-text="${target}"]`);
    const words = fold(input ? input.value : "").split(/\s+/).filter(Boolean);
    const chip = document.querySelector(`[data-filter="${target}"] [data-filter-kind].active`);
    const kind = chip ? chip.dataset.filterKind : "";
    let shown = 0;
    rows.querySelectorAll("[data-kind]").forEach((item) => {
      const text = fold(item.dataset.search || "");
      const keep = words.every((w) => text.includes(w)) && (!kind || item.dataset.kind === kind);
      item.hidden = !keep;
      if (keep) shown += 1;
    });
    const empty = rows.querySelector("[data-filter-empty]");
    if (empty) empty.hidden = shown > 0;
  }
  document.addEventListener("input", (e) => {
    if (e.target.matches("[data-filter-text]")) applyFilters(e.target.dataset.filterText);
  });
  document.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-filter] [data-filter-kind]");
    if (!chip) return;
    const group = chip.closest("[data-filter]");
    group.querySelectorAll("[data-filter-kind]").forEach((c) => {
      c.classList.toggle("active", c === chip);
      c.setAttribute("aria-pressed", c === chip ? "true" : "false");
    });
    applyFilters(group.dataset.filter);
  });

  // Tabs (Bootstrap data API) follow the URL hash, so a link or a redirect can open one: a redirect without a
  // fragment keeps the request's, so a form posted to action="…#admission" comes back on that tab.
  function initTabs() {
    if (!window.bootstrap) return;
    const open = (hash) => {
      const trigger = Array.from(document.querySelectorAll('[data-bs-toggle="tab"]')).find((t) => t.dataset.bsTarget === hash);
      if (trigger) bootstrap.Tab.getOrCreateInstance(trigger).show();
      return Boolean(trigger);
    };
    const pane = location.hash && open(location.hash) && document.getElementById(location.hash.slice(1));
    // Back from a form on this tab: the browser scrolls to the pane, so its result message moves there too.
    if (pane) pane.prepend(...document.querySelectorAll(".main > .alert"));
    window.addEventListener("hashchange", () => open(location.hash));
    document.addEventListener("shown.bs.tab", (e) => {
      const hash = e.target.dataset.bsTarget;
      if (hash && hash !== location.hash) history.replaceState(null, "", hash);
    });
  }

  // Defense sheet: live points while a jury member rates. Mirrors grid_points / DefenseScore.section
  // (models/defense.py): points = weight x cote / 4, N/A and unrated left out; the server recomputes on save.
  // A cote 1 or 4 needs an observed fact (same rule as the server, checked before submitting).
  function initScoring() {
    const fmt = (n) => String(Math.round(n * 10) / 10);
    document.querySelectorAll("form[data-scoring]").forEach((form) => {
      const update = () => {
        const sections = {};
        form.querySelectorAll("[data-criterion]").forEach((row) => {
          const weight = Number(row.dataset.weight);
          const checked = row.querySelector("input[type=radio]:checked");
          const rating = checked ? checked.value : "";
          const points = ["1", "2", "3", "4"].includes(rating) ? weight * Number(rating) / 4 : null;
          const out = row.querySelector("[data-points]");
          if (out) out.textContent = points === null ? (rating === "na" ? "Sans objet" : "—") : fmt(points) + " pts";
          const fact = row.querySelector("textarea");
          const needsFact = rating === "1" || rating === "4";
          if (fact) fact.required = needsFact;
          row.classList.toggle("needs-fact", Boolean(needsFact && fact && !fact.value.trim()));
          const s = (sections[row.dataset.section] ||= { points: 0, weight: 0 });
          if (points !== null) { s.points += points; s.weight += weight; }
        });
        const total = { points: 0, weight: 0 };
        Object.entries(sections).forEach(([key, s]) => {
          form.querySelectorAll("[data-subtotal]").forEach((out) => {
            if (out.dataset.subtotal === key) out.textContent = fmt(s.points) + " / " + s.weight;
          });
          total.points += s.points;
          total.weight += s.weight;
        });
        form.querySelectorAll("[data-total]").forEach((out) => {
          out.textContent = total.weight ? fmt(total.points) + " / " + total.weight + " pts" : "—";
        });
      };
      form.addEventListener("change", update);
      form.addEventListener("input", update);
      update();
    });
  }

  // Signature pad: <div class="js-signature"><canvas> <input type="hidden"> <button class="js-signature-clear">.
  // The drawing is sent as a PNG data URL; left empty if nothing was drawn.
  function initSignature() {
    document.querySelectorAll(".js-signature").forEach((box) => {
      const canvas = box.querySelector("canvas");
      const input = box.querySelector("input[type=hidden]");
      canvas.width = canvas.clientWidth;  // drawing coordinates = displayed pixels
      const ctx = canvas.getContext("2d");
      ctx.lineWidth = 2.5;
      ctx.lineCap = ctx.lineJoin = "round";
      let drawing = false;
      const at = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
      canvas.addEventListener("pointerdown", (e) => {
        drawing = true;
        canvas.setPointerCapture(e.pointerId);
        ctx.beginPath();
        ctx.moveTo(...at(e));
      });
      canvas.addEventListener("pointermove", (e) => {
        if (!drawing) return;
        ctx.lineTo(...at(e));
        ctx.stroke();
      });
      const end = () => { if (drawing) { drawing = false; input.value = canvas.toDataURL("image/png"); } };
      canvas.addEventListener("pointerup", end);
      canvas.addEventListener("pointercancel", end);
      box.querySelector(".js-signature-clear").addEventListener("click", () => {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        input.value = "";
      });
    });
  }

  // Zeus calendar and session forms (form[data-session-form]): "YYYY-MM-DDTHH:MM" values in the school's time zone,
  // computed as UTC so the browser's own time zone never shifts them. The end follows the start (same duration); a
  // free hour of the calendar ([data-slot]) opens the "Programmer" form (#schedule) on that hour; a modal with
  // [data-show-on-load] opens with the page (form sent back with its conflicts, "Programmer une séance" links).
  const parseLocal = (value) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value || "");
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) : NaN;
  };
  const formatLocal = (ms) => new Date(ms).toISOString().slice(0, 16);

  function initCalendar() {
    document.querySelectorAll("form[data-session-form]").forEach((form) => {
      const start = form.querySelector('[name="starts_at"]');
      const end = form.querySelector('[name="ends_at"]');
      if (!start || !end) return;
      start.dataset.previous = start.value;
      start.addEventListener("change", () => {
        const before = parseLocal(start.dataset.previous);
        const after = parseLocal(start.value);
        const duration = parseLocal(end.value) - before;
        if (!Number.isNaN(after) && duration > 0) end.value = formatLocal(after + duration);
        start.dataset.previous = start.value;
      });
    });
    const schedule = document.getElementById("schedule");
    const form = schedule && schedule.querySelector("form[data-session-form]");
    if (form && window.bootstrap) {
      document.addEventListener("click", (e) => {
        const slot = e.target.closest("[data-slot]");
        if (!slot) return;
        const start = form.querySelector('[name="starts_at"]');
        const end = form.querySelector('[name="ends_at"]');
        if (!start || !end) return;
        const duration = parseLocal(end.value) - parseLocal(start.value);
        start.value = slot.dataset.slot;
        start.dataset.previous = start.value;
        end.value = formatLocal(parseLocal(start.value) + (duration > 0 ? duration : 2 * 3600 * 1000));
        bootstrap.Modal.getOrCreateInstance(schedule).show();
      });
    }
    if (window.bootstrap) {
      document.querySelectorAll(".modal[data-show-on-load]").forEach((m) => bootstrap.Modal.getOrCreateInstance(m).show());
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initCalendar();
    initSignature();
    initTimers(document);
    setInterval(tick, 1000);
    initPolling();
    initUnread();
    initCall();
    initStartForm();
    syncRail();
    initTabs();
    initScoring();
  });
})();
