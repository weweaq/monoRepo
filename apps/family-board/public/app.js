(() => {
  "use strict";

  const POLL_MS = 10000;
  const LS_ME = "fb_me";
  const PALETTE = ["#e07a5f", "#3d8f7a", "#d9a441", "#6c7bc4", "#c96a9b", "#4a90a4", "#9a7b4f", "#7a8b5b"];

  const state = {
    today: "",
    members: [],
    items: [],
    summary: { expired: 0, today: 0, soon: 0, total: 0 },
  };
  let me = readStoredMe();
  let onlyMine = false;
  let doneExpanded = false;
  let pendingOps = 0;
  let online = null;
  let fridgeExpiryMode = "none";
  let confirmResolver = null;
  let toastTimer = null;
  let actorHintShown = false;
  let stateChain = Promise.resolve();

  const $ = (id) => document.getElementById(id);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function readStoredMe() {
    const raw = localStorage.getItem(LS_ME);
    if (!raw) return null;
    const num = Number(raw);
    return Number.isInteger(num) ? num : null;
  }

  function memberById(id) {
    if (id === null || id === undefined) return null;
    return state.members.find((m) => m.id === id) || null;
  }

  function memberName(id, fallback) {
    const member = memberById(id);
    return member ? member.name : fallback;
  }

  function shortDate(iso) {
    return iso ? iso.slice(5) : "";
  }

  function shortTime(ts) {
    return ts ? ts.slice(5, 16) : "";
  }

  function addDays(iso, days) {
    const d = new Date(`${iso}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }

  function currentToday() {
    if (state.today) return state.today;
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  // ---------- toast & confirm ----------

  function toast(message, kind = "ok") {
    const node = $("toast");
    node.textContent = message;
    node.className = `toast show${kind === "error" ? " error" : ""}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      node.className = "toast";
    }, 2600);
  }

  function actorHint() {
    if (me !== null || actorHintShown) return "";
    actorHintShown = true;
    return "（可点顶部「我是谁」记录操作人）";
  }

  function askConfirm({ title, message, confirmLabel = "确定", cancelLabel = "取消", danger = false }) {
    return new Promise((resolve) => {
      confirmResolver = resolve;
      $("confirmTitle").textContent = title;
      $("confirmMessage").textContent = message;
      const okBtn = $("confirmOkBtn");
      okBtn.textContent = confirmLabel;
      okBtn.className = danger ? "btn danger" : "btn primary";
      okBtn.disabled = false;
      const cancelBtn = $("confirmCancelBtn");
      cancelBtn.textContent = cancelLabel;
      cancelBtn.disabled = false;
      $("confirmBackdrop").hidden = false;
      okBtn.focus();
    });
  }

  function closeConfirm(result) {
    $("confirmBackdrop").hidden = true;
    const resolve = confirmResolver;
    confirmResolver = null;
    if (resolve) resolve(result);
  }

  // ---------- api & state ----------

  function setOnline(next) {
    if (online === next) return;
    online = next;
    $("offlineBanner").hidden = next;
    const status = $("connStatus");
    status.textContent = next ? "已连接" : "未连接";
    status.classList.toggle("offline", !next);
  }

  async function api(method, path, body, timeoutMs = 8000) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    opts.signal = controller.signal;
    let resp;
    try {
      resp = await fetch(path, opts);
    } catch (err) {
      setOnline(false);
      const error = new Error("连不上看板，请确认电脑上的看板服务已启动");
      error.isNetwork = true;
      throw error;
    } finally {
      clearTimeout(timer);
    }
    setOnline(true);
    let data = null;
    try {
      data = await resp.json();
    } catch (err) {
      data = null;
    }
    if (!resp.ok) {
      const message = data && data.error ? data.error : "操作失败，请稍后重试";
      throw new Error(message);
    }
    return data;
  }

  async function mutate(method, path, body) {
    pendingOps += 1;
    try {
      return await api(method, path, body);
    } finally {
      pendingOps -= 1;
    }
  }

  function loadState({ silent = false } = {}) {
    stateChain = stateChain.then(() => doLoad({ silent })).catch(() => {});
    return stateChain;
  }

  async function doLoad({ silent }) {
    if (pendingOps > 0) return;
    try {
      const data = await api("GET", "/api/state");
      setOnline(true);
      applyState(data);
    } catch (err) {
      if (err.isNetwork) setOnline(false);
      if (!silent) console.warn(err);
    }
  }

  function applyState(data) {
    state.today = data.today || "";
    state.members = Array.isArray(data.members) ? data.members : [];
    state.items = Array.isArray(data.items) ? data.items : [];
    state.summary = data.summary || { expired: 0, today: 0, soon: 0, total: 0 };
    if (me !== null && !memberById(me)) {
      me = null;
      onlyMine = false;
      localStorage.removeItem(LS_ME);
    }
    render();
  }

  async function runAction(fn) {
    try {
      await fn();
    } catch (err) {
      toast(err.message || "操作失败", "error");
    }
    await loadState({ silent: true });
  }

  function mineFilter(item) {
    if (!onlyMine || me === null) return true;
    return item.assignee_id === me || item.assignee_id === null;
  }

  // ---------- render ----------

  function render() {
    renderMeChip();
    renderSummary();
    renderTasks();
    renderDone();
    renderFridge();
  }

  function renderMeChip() {
    const member = me !== null ? memberById(me) : null;
    if (!member) {
      me = null;
      onlyMine = false;
    }
    const chip = $("meBtn");
    chip.textContent = member ? `我是：${member.name}` : "我是谁";
    chip.classList.toggle("me-set", !!member);

    const toggle = $("onlyMineToggle");
    toggle.checked = onlyMine;
    toggle.disabled = !member;
    $("onlyMineWrap").classList.toggle("disabled", !member);

    const banner = $("onlyMineBanner");
    banner.hidden = !(onlyMine && member);
    if (onlyMine && member) {
      $("onlyMineText").textContent = `只看：${member.name}（我负责的 + 全家）`;
    }
  }

  function renderSummary() {
    const s = state.summary;
    const text = $("fridgeSummaryText");
    if (!s.total) {
      text.textContent = "还没有食材";
    } else {
      const frag = document.createDocumentFragment();
      frag.appendChild(el("span", "sum expired", `已过期 ${s.expired}`));
      frag.appendChild(el("span", "sum-dot", "·"));
      frag.appendChild(el("span", "sum today", `今天到期 ${s.today}`));
      frag.appendChild(el("span", "sum-dot", "·"));
      frag.appendChild(el("span", "sum soon", `1–3 天后到期 ${s.soon}`));
      frag.appendChild(el("span", "sum-note", "（不含今天）"));
      text.replaceChildren(frag);
    }

    const pending = state.items.filter((it) => it.kind === "task" && it.status === "todo");
    const overdue = pending.filter((it) => it.due && it.due.state === "overdue").length;
    $("taskSummary").textContent = overdue ? `待办 ${pending.length} 件（逾期 ${overdue}）` : `待办 ${pending.length} 件`;
  }

  function renderTasks() {
    const pending = state.items.filter((it) => it.kind === "task" && it.status === "todo");
    const visible = pending.filter(mineFilter).sort(compareTask);
    $("taskCount").textContent = String(visible.length);
    const list = $("taskList");
    list.replaceChildren(...visible.map(buildTaskCard));
    const empty = $("taskEmpty");
    empty.hidden = visible.length > 0;
    empty.textContent = onlyMine && me !== null ? "没有你负责或全家的待办" : "还没有待办，添加第一件事吧";
  }

  function renderDone() {
    const doneAll = state.items.filter((it) => it.kind === "task" && it.status === "done");
    const visible = doneAll.filter(mineFilter).sort(compareDone);
    $("doneCount").textContent = String(visible.length);
    const toggle = $("doneToggleBtn");
    toggle.textContent = doneExpanded ? "收起" : "展开";
    toggle.setAttribute("aria-expanded", doneExpanded ? "true" : "false");
    $("doneBody").hidden = !doneExpanded;
    $("doneList").replaceChildren(...visible.map(buildDoneCard));
    const empty = $("doneEmpty");
    empty.hidden = visible.length > 0;
    empty.textContent = onlyMine && me !== null ? "没有你负责或全家的已完成事项" : "还没有已完成的事项";
    $("doneFilterHint").hidden = !(onlyMine && me !== null);
    $("clearDoneBtn").disabled = doneAll.length === 0;
  }

  function renderFridge() {
    const fridges = state.items.filter((it) => it.kind === "fridge").sort(compareFridge);
    $("fridgeCount").textContent = String(fridges.length);
    $("fridgeList").replaceChildren(...fridges.map(buildFridgeCard));
    $("fridgeEmpty").hidden = fridges.length > 0;
  }

  function compareTask(a, b) {
    const ad = a.due_date || "9999-12-31";
    const bd = b.due_date || "9999-12-31";
    if (ad !== bd) return ad < bd ? -1 : 1;
    return a.id - b.id;
  }

  function compareFridge(a, b) {
    const ae = a.expires_on || "9999-12-31";
    const be = b.expires_on || "9999-12-31";
    if (ae !== be) return ae < be ? -1 : 1;
    return a.id - b.id;
  }

  function compareDone(a, b) {
    const at = a.completed_at || "";
    const bt = b.completed_at || "";
    if (at !== bt) return at < bt ? 1 : -1;
    return b.id - a.id;
  }

  // ---------- cards ----------

  function assigneeBadge(assigneeId) {
    const member = memberById(assigneeId);
    const badge = el("span", "badge assignee-badge");
    if (member) {
      const dot = el("span", "member-dot small-dot");
      dot.style.background = member.color;
      badge.appendChild(dot);
      badge.appendChild(document.createTextNode(member.name));
    } else {
      badge.classList.add("family-badge");
      badge.textContent = "全家";
    }
    return badge;
  }

  function buildTaskCard(item) {
    const due = item.due || { state: "none", label: "" };
    const li = el("li", `item-card task-card due-${due.state}`);
    const head = el("div", "item-head");
    head.appendChild(el("h3", "item-title", item.title));
    if (due.state !== "none") {
      const dueText = due.state === "upcoming"
        ? `截止 ${shortDate(item.due_date)} · ${due.label}`
        : `${shortDate(item.due_date)} · ${due.label}`;
      head.appendChild(el("span", `badge due-${due.state}`, dueText));
    }
    li.appendChild(head);

    const meta = el("div", "card-meta");
    meta.appendChild(assigneeBadge(item.assignee_id));
    if (due.state === "none") meta.appendChild(el("span", "meta-soft", "无截止日"));
    if (item.note) meta.appendChild(el("span", "note-text", item.note));
    li.appendChild(meta);

    const actions = el("div", "item-actions");
    const doneBtn = el("button", "btn primary small", "完成");
    doneBtn.type = "button";
    doneBtn.addEventListener("click", async () => {
      doneBtn.disabled = true;
      await runAction(async () => {
        await mutate("PATCH", `/api/items/${item.id}`, { status: "done", actor_id: me });
        toast(`已完成：${item.title}${actorHint()}`);
      });
    });
    const editBtn = el("button", "btn ghost small", "编辑");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => openTaskModal(item));
    const delBtn = el("button", "btn danger-ghost small", "删除");
    delBtn.type = "button";
    delBtn.addEventListener("click", () => deleteTask(item));
    actions.append(doneBtn, editBtn, delBtn);
    li.appendChild(actions);
    return li;
  }

  function buildDoneCard(item) {
    const li = el("li", "item-card done-card");
    const head = el("div", "item-head");
    head.appendChild(el("h3", "item-title", item.title));
    li.appendChild(head);

    const meta = el("div", "card-meta");
    const who = memberName(item.completed_by, "未指定");
    const when = item.completed_at ? shortTime(item.completed_at) : "时间未知";
    meta.appendChild(el("span", "meta-soft", `完成人：${who} · ${when}`));
    meta.appendChild(assigneeBadge(item.assignee_id));
    if (item.note) meta.appendChild(el("span", "note-text", item.note));
    li.appendChild(meta);

    const actions = el("div", "item-actions");
    const reopenBtn = el("button", "btn ghost small", "重新打开");
    reopenBtn.type = "button";
    reopenBtn.addEventListener("click", async () => {
      reopenBtn.disabled = true;
      await runAction(async () => {
        await mutate("PATCH", `/api/items/${item.id}`, { status: "todo" });
        toast(`已重新打开：${item.title}`);
      });
    });
    actions.appendChild(reopenBtn);
    li.appendChild(actions);
    return li;
  }

  function buildFridgeCard(item) {
    const expiry = item.expiry || { state: "none", label: "无日期" };
    const li = el("li", `item-card fridge-card expiry-${expiry.state}`);
    const head = el("div", "item-head");
    head.appendChild(el("h3", "item-title", item.title));
    head.appendChild(el("span", `badge expiry-${expiry.state}`, expiry.label));
    li.appendChild(head);

    const meta = el("div", "card-meta");
    meta.appendChild(el("span", "meta-soft", item.expires_on ? `到期日 ${item.expires_on}` : "未填到期日"));
    meta.appendChild(el("span", "meta-soft", `添加人：${memberName(item.created_by, "未指定")}`));
    if (item.note) meta.appendChild(el("span", "note-text", item.note));
    li.appendChild(meta);

    const actions = el("div", "item-actions");
    const usedBtn = el("button", "btn primary small", "用掉了");
    usedBtn.type = "button";
    usedBtn.addEventListener("click", () => useFridge(item));
    const editBtn = el("button", "btn ghost small", "编辑");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => openFridgeModal(item));
    const trashBtn = el("button", "btn danger-ghost small", "扔掉了");
    trashBtn.type = "button";
    trashBtn.addEventListener("click", () => trashFridge(item));
    actions.append(usedBtn, editBtn, trashBtn);
    li.appendChild(actions);
    return li;
  }

  async function deleteTask(item) {
    const ok = await askConfirm({
      title: "删除待办",
      message: `确定删除待办「${item.title}」吗？删除后不可恢复。`,
      confirmLabel: "删除",
      danger: true,
    });
    if (!ok) return;
    await runAction(async () => {
      await mutate("DELETE", `/api/items/${item.id}`);
      toast(`已删除：${item.title}`);
    });
  }

  async function useFridge(item) {
    const ok = await askConfirm({
      title: "用掉了",
      message: `确定把「${item.title}」标记为用掉了并移除吗？`,
      confirmLabel: "用掉了",
    });
    if (!ok) return;
    await runAction(async () => {
      await mutate("DELETE", `/api/items/${item.id}`);
      toast(`已用掉：${item.title}`);
    });
  }

  async function trashFridge(item) {
    const ok = await askConfirm({
      title: "扔掉食材",
      message: `确定扔掉「${item.title}」并移除吗？已过期的食材记得看一眼有没有坏。`,
      confirmLabel: "扔掉了",
      danger: true,
    });
    if (!ok) return;
    await runAction(async () => {
      await mutate("DELETE", `/api/items/${item.id}`);
      toast(`已扔掉：${item.title}`);
    });
  }

  // ---------- modal helpers ----------

  function openModal(title, content) {
    $("modalTitle").textContent = title;
    $("modalBody").replaceChildren(content);
    $("modalBackdrop").hidden = false;
    document.body.classList.add("modal-open");
    const first = content.querySelector("input, select, textarea, button");
    if (first) setTimeout(() => first.focus(), 30);
  }

  function closeModal() {
    $("modalBackdrop").hidden = true;
    $("modalBody").replaceChildren();
    document.body.classList.remove("modal-open");
  }

  function labeled(labelText, input) {
    const wrapper = el("label", "field");
    wrapper.appendChild(el("span", "field-label", labelText));
    wrapper.appendChild(input);
    return wrapper;
  }

  function buildActions(cancelText, saveText) {
    const actions = el("div", "modal-actions");
    const cancelBtn = el("button", "btn ghost", cancelText);
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", closeModal);
    const saveBtn = el("button", "btn primary", saveText);
    saveBtn.type = "submit";
    actions.append(cancelBtn, saveBtn);
    return { node: actions, saveBtn };
  }

  function openVoiceModal() {
    const form = el("form", "form-grid");
    const hint = el("p", "hint", "会通过小度语音播报。最多 500 字；请确认周围环境适合外放。");
    const textarea = el("textarea", "text-input");
    textarea.rows = 7;
    textarea.disabled = true;
    textarea.placeholder = "正在生成今日摘要…";
    textarea.setAttribute("aria-label", "小度语音播报文字");
    const count = el("p", "hint voice-count", "正在生成今日摘要…");
    form.append(hint, labeled("播报文字", textarea), count);
    const { node: actions, saveBtn } = buildActions("取消", "发送播报");
    form.appendChild(actions);

    let maxChars = 500;
    let sending = false;
    const charCount = () => Array.from(textarea.value).length;
    const updateCount = () => {
      const n = charCount();
      count.textContent = `${n} / ${maxChars} 字`;
      count.classList.toggle("over", n > maxChars);
      saveBtn.disabled = sending || n === 0 || n > maxChars;
    };
    textarea.addEventListener("input", updateCount);
    saveBtn.disabled = true;

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = textarea.value.trim();
      const n = Array.from(text).length;
      if (!n) {
        toast("请先输入要播报的文字", "error");
        textarea.focus();
        return;
      }
      if (n > maxChars) {
        toast(`播报文字不能超过 ${maxChars} 字`, "error");
        textarea.focus();
        return;
      }
      sending = true;
      textarea.disabled = true;
      saveBtn.textContent = "发送中…";
      updateCount();
      try {
        const data = await api("POST", "/api/voice/speak", { text }, 60000);
        closeModal();
        toast(`已发送到小度（${data.chars} 字）`);
      } catch (err) {
        toast(err.message || "小度语音播报失败", "error");
        sending = false;
        textarea.disabled = false;
        saveBtn.textContent = "发送播报";
        updateCount();
        textarea.focus();
      }
    });

    const wrap = el("div", "modal-content");
    wrap.appendChild(form);
    openModal("小度语音播报", wrap);

    api("GET", "/api/voice/summary")
      .then((data) => {
        if (!textarea.isConnected) return;
        maxChars = Number(data.max_chars) || 500;
        textarea.value = data.text || "";
        textarea.disabled = false;
        textarea.placeholder = "输入要播报的文字";
        updateCount();
        textarea.focus();
      })
      .catch((err) => {
        if (!textarea.isConnected) return;
        textarea.disabled = false;
        textarea.placeholder = "可以在这里手动输入播报文字";
        updateCount();
        toast(err.message || "读取今日摘要失败", "error");
      });
  }

  // ---------- task / fridge forms ----------

  function openTaskModal(item) {
    const editing = !!item;
    const form = el("form", "form-grid");

    const titleInput = el("input", "text-input");
    titleInput.type = "text";
    titleInput.maxLength = 100;
    titleInput.required = true;
    titleInput.value = item ? item.title : "";
    titleInput.placeholder = "要做什么？如 周五前交物业费";

    const assigneeSelect = el("select", "text-input");
    const familyOption = el("option", "", "全家");
    familyOption.value = "";
    assigneeSelect.appendChild(familyOption);
    state.members.forEach((member) => {
      const option = el("option", "", member.name);
      option.value = String(member.id);
      assigneeSelect.appendChild(option);
    });
    assigneeSelect.value = item && item.assignee_id !== null && item.assignee_id !== undefined
      ? String(item.assignee_id)
      : "";

    const dueInput = el("input", "text-input");
    dueInput.type = "date";
    dueInput.value = item && item.due_date ? item.due_date : "";

    const noteInput = el("textarea", "text-input");
    noteInput.maxLength = 500;
    noteInput.rows = 3;
    noteInput.placeholder = "可选，例如带门禁卡";
    noteInput.value = item ? item.note || "" : "";

    form.append(
      labeled("标题", titleInput),
      labeled("负责人", assigneeSelect),
      labeled("截止日", dueInput),
      labeled("备注", noteInput),
    );
    const { node: actions, saveBtn } = buildActions("取消", editing ? "保存" : "添加待办");
    form.appendChild(actions);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const title = titleInput.value.trim();
      if (!title) {
        toast("标题不能为空", "error");
        titleInput.focus();
        return;
      }
      const payload = {
        title,
        note: noteInput.value,
        assignee_id: assigneeSelect.value ? Number(assigneeSelect.value) : null,
        due_date: dueInput.value || null,
      };
      saveBtn.disabled = true;
      try {
        if (editing) {
          await mutate("PATCH", `/api/items/${item.id}`, payload);
          toast("已保存待办");
        } else {
          await mutate("POST", "/api/items", { kind: "task", ...payload, created_by: me });
          toast(`已添加待办${actorHint()}`);
        }
        closeModal();
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, "error");
        saveBtn.disabled = false;
      }
    });

    const wrap = el("div", "modal-content");
    wrap.appendChild(form);
    openModal(editing ? "编辑待办" : "添加待办", wrap);
  }

  function openFridgeModal(item) {
    const editing = !!item;
    const form = el("form", "form-grid");

    const titleInput = el("input", "text-input");
    titleInput.type = "text";
    titleInput.maxLength = 100;
    titleInput.required = true;
    titleInput.value = item ? item.title : "";
    titleInput.placeholder = "食材名称，如 牛奶";

    const expiryInput = el("input", "text-input");
    expiryInput.type = "date";
    expiryInput.value = item && item.expires_on ? item.expires_on : "";

    const noteInput = el("textarea", "text-input");
    noteInput.maxLength = 500;
    noteInput.rows = 3;
    noteInput.placeholder = "可选，例如 2 盒 / 谁买的";
    noteInput.value = item ? item.note || "" : "";

    form.append(
      labeled("食材名称", titleInput),
      labeled("到期日", expiryInput),
      labeled("备注", noteInput),
    );
    const { node: actions, saveBtn } = buildActions("取消", editing ? "保存" : "添加食材");
    form.appendChild(actions);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const title = titleInput.value.trim();
      if (!title) {
        toast("请填写食材名称", "error");
        titleInput.focus();
        return;
      }
      const payload = {
        title,
        note: noteInput.value,
        expires_on: expiryInput.value || null,
      };
      saveBtn.disabled = true;
      try {
        if (editing) {
          await mutate("PATCH", `/api/items/${item.id}`, payload);
          toast("已保存食材");
        } else {
          await mutate("POST", "/api/items", { kind: "fridge", ...payload, created_by: me });
          toast(`已添加食材${actorHint()}`);
        }
        closeModal();
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, "error");
        saveBtn.disabled = false;
      }
    });

    const wrap = el("div", "modal-content");
    wrap.appendChild(form);
    openModal(editing ? "编辑食材" : "添加食材", wrap);
  }

  // ---------- members & actor ----------

  function swatchPicker(initialColor, { includeAuto = false } = {}) {
    const row = el("div", "swatch-row");
    let selected = initialColor || null;
    const autoBtn = includeAuto ? el("button", "swatch auto-swatch", "自动") : null;
    const buttons = [];

    function refresh() {
      if (autoBtn) autoBtn.classList.toggle("active", selected === null);
      buttons.forEach((btn) => btn.classList.toggle("active", btn.dataset.color === selected));
    }

    if (autoBtn) {
      autoBtn.type = "button";
      autoBtn.addEventListener("click", () => {
        selected = null;
        refresh();
      });
      row.appendChild(autoBtn);
    }
    PALETTE.forEach((color) => {
      const btn = el("button", "swatch");
      btn.type = "button";
      btn.style.background = color;
      btn.dataset.color = color;
      btn.setAttribute("aria-label", `颜色 ${color}`);
      btn.addEventListener("click", () => {
        if (includeAuto && selected === color) selected = null;
        else selected = color;
        refresh();
      });
      buttons.push(btn);
      row.appendChild(btn);
    });
    refresh();
    return { node: row, getColor: () => selected };
  }

  function renderMembersModal() {
    const wrap = el("div", "modal-content");
    wrap.appendChild(el("p", "hint", "只填名字就行，颜色会自动分配；不建成员也能直接记待办和冰箱。"));

    const addForm = el("form", "member-add-form");
    const addInput = el("input", "text-input");
    addInput.type = "text";
    addInput.maxLength = 20;
    addInput.placeholder = "成员名字，如 小明";
    addInput.setAttribute("aria-label", "新成员名字");
    const picker = swatchPicker(null, { includeAuto: true });
    const addBtn = el("button", "btn primary", "添加成员");
    addBtn.type = "submit";
    addForm.append(addInput, picker.node, addBtn);
    addForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const name = addInput.value.trim();
      if (!name) {
        toast("请填写成员名字", "error");
        addInput.focus();
        return;
      }
      addBtn.disabled = true;
      try {
        const payload = { name };
        if (picker.getColor()) payload.color = picker.getColor();
        await mutate("POST", "/api/members", payload);
        toast(`已添加成员：${name}`);
        await loadState({ silent: true });
        renderMembersModal();
      } catch (err) {
        toast(err.message, "error");
        addBtn.disabled = false;
        addInput.focus();
      }
    });
    wrap.appendChild(addForm);

    const list = el("ul", "member-list");
    if (state.members.length === 0) {
      list.appendChild(el("li", "empty", "还没有成员"));
    }
    state.members.forEach((member) => list.appendChild(buildMemberRow(member)));
    wrap.appendChild(list);
    openModal("成员管理", wrap);
  }

  function buildMemberRow(member) {
    const row = el("li", "member-row");
    const dot = el("span", "member-dot");
    dot.style.background = member.color;
    const name = el("span", "member-name", member.name);
    const editBtn = el("button", "btn ghost small", "编辑");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => row.replaceWith(buildMemberEditRow(member)));
    const delBtn = el("button", "btn danger-ghost small", "删除");
    delBtn.type = "button";
    delBtn.addEventListener("click", async () => {
      const count = state.items.filter((it) => it.assignee_id === member.id).length;
      const ok = await askConfirm({
        title: "删除成员",
        message: `删除「${member.name}」后，名下 ${count} 个条目将变为未分配（全家），历史完成人不再显示。确定删除吗？`,
        confirmLabel: "删除成员",
        danger: true,
      });
      if (!ok) return;
      delBtn.disabled = true;
      try {
        const res = await mutate("DELETE", `/api/members/${member.id}`);
        if (me === member.id) {
          me = null;
          onlyMine = false;
          localStorage.removeItem(LS_ME);
        }
        toast(`已删除成员，${res.unassigned} 个条目变为未分配`);
        await loadState({ silent: true });
        renderMembersModal();
      } catch (err) {
        toast(err.message, "error");
        delBtn.disabled = false;
      }
    });
    row.append(dot, name, editBtn, delBtn);
    return row;
  }

  function buildMemberEditRow(member) {
    const row = el("li", "member-row editing");
    const main = el("div", "member-row-main");
    const input = el("input", "text-input");
    input.type = "text";
    input.maxLength = 20;
    input.value = member.name;
    input.setAttribute("aria-label", "成员名字");
    const picker = swatchPicker(member.color, { includeAuto: false });
    const saveBtn = el("button", "btn primary small", "保存");
    saveBtn.type = "button";
    const cancelBtn = el("button", "btn ghost small", "取消");
    cancelBtn.type = "button";
    saveBtn.addEventListener("click", async () => {
      const name = input.value.trim();
      if (!name) {
        toast("成员名字不能为空", "error");
        input.focus();
        return;
      }
      saveBtn.disabled = true;
      try {
        await mutate("PATCH", `/api/members/${member.id}`, { name, color: picker.getColor() });
        toast("已保存成员");
        await loadState({ silent: true });
        renderMembersModal();
      } catch (err) {
        toast(err.message, "error");
        saveBtn.disabled = false;
      }
    });
    cancelBtn.addEventListener("click", () => row.replaceWith(buildMemberRow(member)));
    main.append(input, saveBtn, cancelBtn);
    row.append(main, picker.node);
    return row;
  }

  function openActorModal() {
    const wrap = el("div", "modal-content");
    wrap.appendChild(el("p", "hint", "选一下你是谁，方便记录谁完成了任务；共用平板或电脑换人时，记得在这里换人。"));

    if (state.members.length === 0) {
      wrap.appendChild(el("p", "empty", "还没有成员，去「成员管理」添加成员后就能选择。"));
      const manageBtn = el("button", "btn primary", "去成员管理");
      manageBtn.type = "button";
      manageBtn.addEventListener("click", () => renderMembersModal());
      wrap.appendChild(manageBtn);
    } else {
      const list = el("div", "actor-list");
      state.members.forEach((member) => {
        const btn = el("button", "actor-option");
        btn.type = "button";
        const dot = el("span", "member-dot");
        dot.style.background = member.color;
        btn.append(dot, el("span", "", member.name));
        if (me === member.id) {
          btn.classList.add("active");
          btn.appendChild(el("span", "current-tag", "当前"));
        }
        btn.addEventListener("click", () => setActor(member.id));
        list.appendChild(btn);
      });
      wrap.appendChild(list);
    }

    if (me !== null) {
      const clearBtn = el("button", "link-btn", "清除身份（之后操作记为未指定）");
      clearBtn.type = "button";
      clearBtn.addEventListener("click", () => setActor(null));
      wrap.appendChild(clearBtn);
    }
    openModal("我是谁 / 换人", wrap);
  }

  function setActor(newId) {
    const prev = me;
    const wasOnly = onlyMine;
    me = newId;
    if (newId === null) localStorage.removeItem(LS_ME);
    else localStorage.setItem(LS_ME, String(newId));
    if (prev !== newId && onlyMine) onlyMine = false;
    closeModal();
    render();
    if (newId === null) {
      toast("已清除身份，操作记为未指定");
      return;
    }
    const name = memberName(newId, "");
    if (prev !== newId && wasOnly) toast(`已切换为 ${name}，已关闭「只看我的」`);
    else if (prev === newId) toast(`当前是 ${name}`);
    else toast(`已切换为 ${name}`);
  }

  // ---------- events ----------

  function hideMoreMenu() {
    $("moreMenu").hidden = true;
    $("moreBtn").setAttribute("aria-expanded", "false");
  }

  function scrollToFridge() {
    const target = $("fridgeSection");
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }

  function setFridgeExpiryMode(mode) {
    fridgeExpiryMode = mode;
    document.querySelectorAll("#expiryChips .chip-btn").forEach((btn) => {
      const active = btn.dataset.offset === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    const customInput = $("quickFridgeCustomDate");
    customInput.hidden = mode !== "custom";
    if (mode === "custom") customInput.focus();
  }

  async function refreshNow() {
    hideMoreMenu();
    await loadState({ silent: true });
    if (online) toast("已刷新");
    else toast("连不上看板，请检查电脑上的服务", "error");
  }

  function bindEvents() {
    $("meBtn").addEventListener("click", () => {
      hideMoreMenu();
      openActorModal();
    });
    $("refreshBtn").addEventListener("click", refreshNow);
    $("refreshBtnMobile").addEventListener("click", refreshNow);
    $("retryBtn").addEventListener("click", () => loadState({ silent: true }));
    $("membersBtn").addEventListener("click", () => {
      hideMoreMenu();
      renderMembersModal();
    });
    $("membersBtnMobile").addEventListener("click", () => {
      hideMoreMenu();
      renderMembersModal();
    });
    $("voiceBtn").addEventListener("click", () => {
      hideMoreMenu();
      openVoiceModal();
    });
    $("voiceBtnMobile").addEventListener("click", () => {
      hideMoreMenu();
      openVoiceModal();
    });
    $("moreBtn").addEventListener("click", () => {
      const menu = $("moreMenu");
      const willShow = menu.hidden;
      menu.hidden = !willShow;
      $("moreBtn").setAttribute("aria-expanded", willShow ? "true" : "false");
    });
    document.addEventListener("click", (event) => {
      const menu = $("moreMenu");
      if (menu.hidden) return;
      const moreBtn = $("moreBtn");
      if (menu.contains(event.target) || event.target === moreBtn || moreBtn.contains(event.target)) return;
      hideMoreMenu();
    });

    $("modalCloseBtn").addEventListener("click", closeModal);
    $("modalBackdrop").addEventListener("click", (event) => {
      if (event.target === $("modalBackdrop")) closeModal();
    });
    $("confirmCancelBtn").addEventListener("click", () => closeConfirm(false));
    $("confirmOkBtn").addEventListener("click", () => closeConfirm(true));
    $("confirmBackdrop").addEventListener("click", (event) => {
      if (event.target === $("confirmBackdrop")) closeConfirm(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (!$("confirmBackdrop").hidden) closeConfirm(false);
      else if (!$("modalBackdrop").hidden) closeModal();
    });

    $("fridgeSummaryBtn").addEventListener("click", scrollToFridge);
    document.querySelectorAll("#expiryChips .chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => setFridgeExpiryMode(btn.dataset.offset));
    });

    $("quickTaskForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = $("quickTaskInput");
      const title = input.value.trim();
      if (!title) {
        toast("请先写待办内容", "error");
        input.focus();
        return;
      }
      const btn = $("quickTaskBtn");
      btn.disabled = true;
      try {
        await mutate("POST", "/api/items", { kind: "task", title, created_by: me });
        input.value = "";
        toast(`已添加待办：${title}${actorHint()}`);
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        input.focus();
      }
    });

    $("quickFridgeForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = $("quickFridgeInput");
      const title = input.value.trim();
      if (!title) {
        toast("请填写食材名称", "error");
        input.focus();
        return;
      }
      let expiresOn = null;
      if (fridgeExpiryMode === "custom") {
        expiresOn = $("quickFridgeCustomDate").value || null;
        if (!expiresOn) {
          toast("请选择自定义到期日", "error");
          $("quickFridgeCustomDate").focus();
          return;
        }
      } else if (fridgeExpiryMode !== "none") {
        expiresOn = addDays(currentToday(), Number(fridgeExpiryMode));
      }
      const btn = $("quickFridgeBtn");
      btn.disabled = true;
      try {
        await mutate("POST", "/api/items", { kind: "fridge", title, expires_on: expiresOn, created_by: me });
        input.value = "";
        $("quickFridgeCustomDate").value = "";
        setFridgeExpiryMode("none");
        toast(`已记下：${title}${actorHint()}`);
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        input.focus();
      }
    });

    $("onlyMineToggle").addEventListener("change", (event) => {
      if (!me) {
        event.target.checked = false;
        return;
      }
      onlyMine = event.target.checked;
      render();
      if (onlyMine) toast("只看我负责的和全家的待办");
    });
    $("clearFilterBtn").addEventListener("click", () => {
      onlyMine = false;
      render();
    });

    $("doneToggleBtn").addEventListener("click", () => {
      doneExpanded = !doneExpanded;
      renderDone();
    });

    $("clearDoneBtn").addEventListener("click", async () => {
      const allDone = state.items.filter((it) => it.kind === "task" && it.status === "done").length;
      if (allDone === 0) {
        toast("没有已完成的事项");
        return;
      }
      const ok = await askConfirm({
        title: "清空已完成",
        message: `确定清空全部 ${allDone} 条已完成待办吗？冰箱食材不受影响。`,
        confirmLabel: "清空",
        danger: true,
      });
      if (!ok) return;
      const btn = $("clearDoneBtn");
      btn.disabled = true;
      try {
        const res = await mutate("DELETE", "/api/items/done");
        toast(`已清空 ${res.deleted} 条已完成`);
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = state.items.filter((it) => it.kind === "task" && it.status === "done").length === 0;
      }
    });

    $("newTaskDetailBtn").addEventListener("click", () => openTaskModal(null));
    $("newFridgeDetailBtn").addEventListener("click", () => openFridgeModal(null));
  }

  function init() {
    bindEvents();
    setFridgeExpiryMode("none");
    loadState();
    setInterval(() => loadState({ silent: true }), POLL_MS);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) loadState({ silent: true });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
