(() => {
  "use strict";

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";

  let state = null;
  let currentView = "dashboard";
  let dashSelectedMonth = null; // "YYYY-MM" ou "ALL"
  let dashScope = "all"; // "all" (Saídas Totais: Conta + Crédito) | "conta" (À Vista) | "credito" (Cartão)
  let dashInspectorMode = "category"; // "category" | "balance" | "income"
  let dashSelectedCategory = null;
  let dashTxType = "ALL"; // "ALL" | "EXPENSE" | "INCOME"
  let dashTxSort = "date_desc"; // "date_desc" (agrupado por dia) | "amount_desc"
  let dashShowAllRecent = false;
  let privacyMode = false;
  let activeTheme = "gold";
  let selected7dIndex = 6;

  const MONTH_SHORT_PT = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"];
  const MONTH_FULL_PT = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
  ];

  // Estado da tela Análise e Modal
  let anHorizon = "history";
  let anPaymentFilter = null;
  let anCategoryFilter = null;
  let anSelectedMonthIndex = 5;
  let modalKind = "EXPENSE";
  let lastCatalogSignature = "";

  function normalizeKey(str) {
    return String(str || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .trim();
  }

  function isIncomeCategory(catId) {
    const meta = (state?.categories || []).find((c) => c.id === catId);
    if (meta && meta.kind === "INCOME") return true;
    const norm = normalizeKey(catId);
    return ["receita", "receitas", "recebimento", "recebimentos", "renda", "salario", "entrada"].includes(norm);
  }

  function isIncomeTx(tx) {
    return Boolean(tx && isIncomeCategory(tx.category));
  }

  function isCreditPayment(payId) {
    const norm = normalizeKey(payId);
    return norm.includes("credit") || norm === "cc";
  }

  function isInvoicePaymentTx(tx) {
    if (!tx || isIncomeTx(tx) || isCreditPayment(tx.payment_method)) return false;
    return normalizeKey(tx.category).includes("fatura");
  }

  function getMonthsWithDetailedCredit() {
    const set = new Set();
    (state?.transactions || []).forEach((tx) => {
      if (tx.status === "CONFIRMED" && !isIncomeTx(tx) && isCreditPayment(tx.payment_method)) {
        const ym = (tx.tx_date || "").slice(0, 7);
        if (ym.length === 7) set.add(ym);
      }
    });
    return set;
  }

  function getIncomeCategoryId() {
    const found = (state?.categories || []).find((c) => c.kind === "INCOME");
    return found ? found.id : "Receita";
  }

  function getDefaultExpenseCategoryId() {
    const cats = (state?.categories || []).filter((c) => c.kind !== "INCOME");
    const preferred = cats.find((c) => normalizeKey(c.id).includes("comida")) || cats[0];
    return preferred ? preferred.id : "Outros";
  }

  function getDefaultPaymentId(kind) {
    const methods = state?.payment_methods || [];
    if (kind === "INCOME") {
      const pix = methods.find((p) => normalizeKey(p.id).includes("pix"));
      const deb = methods.find((p) => normalizeKey(p.id).includes("debit"));
      return (pix || deb || methods[0])?.id || "Pix";
    }
    const cred = methods.find((p) => isCreditPayment(p.id));
    return (cred || methods[0])?.id || "Crédito";
  }

  const brlFormatter = new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
  });

  function formatBRL(cents) {
    if (privacyMode) return "R$ •••••";
    return brlFormatter.format((Number(cents) || 0) / 100);
  }

  function formatBRLRich(cents, prefix = "") {
    if (privacyMode) return "R$ •••••";
    const formatted = brlFormatter.format(Math.abs(Number(cents) || 0) / 100);
    const idx = formatted.lastIndexOf(",");
    if (idx === -1) return `${escapeHtml(prefix)}${escapeHtml(formatted)}`;
    const main = formatted.slice(0, idx);
    const dec = formatted.slice(idx);
    return `${escapeHtml(prefix)}${escapeHtml(main)}<span class="money-cents">${escapeHtml(dec)}</span>`;
  }

  function applyTheme(themeId, persist = true) {
    const valid = ["gold", "emerald", "plum", "slate"];
    activeTheme = valid.includes(themeId) ? themeId : "gold";
    document.documentElement.dataset.theme = activeTheme;
    document.querySelectorAll("[data-theme-pick]").forEach((btn) => {
      const isAct = btn.dataset.themePick === activeTheme;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-pressed", String(isAct));
    });
    if (persist) {
      try {
        localStorage.setItem("financeiro_theme", activeTheme);
      } catch (_) {}
    }
  }

  function syncPrivacyButtons() {
    const deskBtn = document.getElementById("btnPrivacyToggle");
    const deskIcon = document.getElementById("btnPrivacyIcon");
    const deskLbl = document.getElementById("btnPrivacyLabel");
    const mobBtn = document.getElementById("btnMobilePrivacyToggle");
    if (deskBtn) deskBtn.setAttribute("aria-pressed", String(privacyMode));
    if (deskIcon) deskIcon.textContent = privacyMode ? "🙈" : "👁";
    if (deskLbl) deskLbl.textContent = privacyMode ? "Valores Ocultos" : "Modo Privacidade";
    if (mobBtn) {
      mobBtn.setAttribute("aria-pressed", String(privacyMode));
      mobBtn.textContent = privacyMode ? "🙈" : "👁";
    }
  }

  function togglePrivacyMode() {
    privacyMode = !privacyMode;
    try {
      localStorage.setItem("financeiro_privacy", privacyMode ? "1" : "0");
    } catch (_) {}
    syncPrivacyButtons();
    renderAll();
  }

  function initPreferences() {
    try {
      const savedTheme = localStorage.getItem("financeiro_theme");
      applyTheme(savedTheme || "gold", false);
      privacyMode = localStorage.getItem("financeiro_privacy") === "1";
    } catch (_) {
      applyTheme("gold", false);
      privacyMode = false;
    }
    syncPrivacyButtons();
    const sortSel = document.getElementById("dashTxSortSelect");
    if (sortSel) sortSel.value = dashTxSort;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDateBR(iso) {
    if (!iso || iso.length < 10) return "-";
    const [y, m, d] = iso.slice(0, 10).split("-");
    return `${d}/${m}/${y}`;
  }

  function categoryMeta(catId) {
    const exact = (state?.categories || []).find((c) => c.id === catId);
    if (exact) return exact;
    const norm = normalizeKey(catId);
    const byNorm = (state?.categories || []).find((c) => normalizeKey(c.id) === norm);
    if (byNorm) return byNorm;
    return {
      id: catId || "Outros",
      label: catId || "Outros",
      color: isIncomeCategory(catId) ? "#34D399" : "#94A3B8",
      kind: isIncomeCategory(catId) ? "INCOME" : "EXPENSE",
    };
  }

  function paymentMeta(payId) {
    const exact = (state?.payment_methods || []).find((p) => p.id === payId);
    if (exact) return exact;
    const norm = normalizeKey(payId);
    const byNorm = (state?.payment_methods || []).find((p) => normalizeKey(p.id) === norm);
    if (byNorm) return byNorm;
    return {
      id: payId || "Outro",
      label: payId || "Outro",
      short: payId || "Outro",
    };
  }

  function showToast(message) {
    const container = document.getElementById("toastContainer");
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (options.method && options.method !== "GET") {
      headers["X-CSRF-Token"] = csrfToken;
    }
    if (options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.json);
      delete options.json;
    }
    const resp = await fetch(url, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `Erro HTTP ${resp.status}`);
    }
    return data;
  }

  async function refreshState() {
    state = await apiFetch("/api/state");
    syncCatalogControls();
    syncDashMonthSelection();
    renderAll();
  }

  function syncCatalogControls() {
    if (!state) return;
    const cardSet = new Set(state.cards || []);
    (state.transactions || []).forEach((tx) => {
      if (tx.bank_name) cardSet.add(tx.bank_name);
    });
    const allCards = Array.from(cardSet).sort((a, b) => a.localeCompare(b, "pt-BR"));

    const sig = JSON.stringify({
      c: (state.categories || []).map((x) => x.id),
      p: (state.payment_methods || []).map((x) => x.id),
      k: allCards,
    });
    if (sig === lastCatalogSignature) return;
    lastCatalogSignature = sig;

    const txCat = document.getElementById("txCategory");
    const prevTxCat = txCat.value;
    txCat.innerHTML = "";
    (state.categories || []).forEach((c) => {
      if (c.kind !== "INCOME") {
        txCat.add(new Option(c.label, c.id));
      }
    });
    if (prevTxCat && Array.from(txCat.options).some((o) => o.value === prevTxCat)) {
      txCat.value = prevTxCat;
    }

    const txCatFilter = document.getElementById("txCategoryFilter");
    const prevCatFilter = txCatFilter.value;
    txCatFilter.innerHTML = "";
    txCatFilter.add(new Option("Todas as categorias", ""));
    (state.categories || []).forEach((c) => {
      txCatFilter.add(new Option(c.label, c.id));
    });
    txCatFilter.value = Array.from(txCatFilter.options).some((o) => o.value === prevCatFilter) ? prevCatFilter : "";

    const txPay = document.getElementById("txPayment");
    const prevTxPay = txPay.value;
    txPay.innerHTML = "";
    (state.payment_methods || []).forEach((p) => {
      txPay.add(new Option(p.label, p.id));
    });
    if (prevTxPay && Array.from(txPay.options).some((o) => o.value === prevTxPay)) {
      txPay.value = prevTxPay;
    }

    const txPayFilter = document.getElementById("txPaymentFilter");
    const prevPayFilter = txPayFilter.value;
    txPayFilter.innerHTML = "";
    txPayFilter.add(new Option("Todos os meios", ""));
    (state.payment_methods || []).forEach((p) => {
      txPayFilter.add(new Option(p.label, p.id));
    });
    txPayFilter.value = Array.from(txPayFilter.options).some((o) => o.value === prevPayFilter) ? prevPayFilter : "";

    const cardsList = document.getElementById("cardsDatalist");
    cardsList.innerHTML = allCards.map((card) => `<option value="${escapeHtml(card)}"></option>`).join("");
  }

  function formatYmShort(ym) {
    if (!ym || ym.length < 7) return "";
    const y = ym.slice(2, 4);
    const m = Number(ym.slice(5, 7));
    return m >= 1 && m <= 12 ? `${MONTH_SHORT_PT[m - 1]}/${y}` : ym;
  }

  function makeMonthSlot(ym) {
    const y = Number(ym.slice(0, 4));
    const m = Number(ym.slice(5, 7));
    return {
      ym,
      year: y,
      month: m,
      short_label: `${MONTH_SHORT_PT[m - 1]}/${String(y).slice(-2)}`,
      full_label: `${MONTH_FULL_PT[m - 1]} de ${y}`,
    };
  }

  function getDashboardMonthsList() {
    const map = new Map();
    (state?.available_months || []).forEach((m) => map.set(m.ym, m));
    return Array.from(map.values()).sort((a, b) => a.ym.localeCompare(b.ym));
  }

  function syncDashMonthSelection() {
    const months = getDashboardMonthsList();
    const sel = document.getElementById("dashMonthSelect");
    if (!sel) return;

    const validYms = new Set(months.map((m) => m.ym));
    if (!dashSelectedMonth || (dashSelectedMonth !== "ALL" && !validYms.has(dashSelectedMonth))) {
      dashSelectedMonth = validYms.has(state.latest_month)
        ? state.latest_month
        : months.length
          ? months[months.length - 1].ym
          : "ALL";
    }

    sel.innerHTML = "";
    // Mais recentes primeiro no dropdown para navegação instantânea
    [...months].reverse().forEach((m) => {
      const label = m.ym === state.latest_month ? `${m.full_label} (Último)` : m.full_label;
      sel.add(new Option(label, m.ym));
    });
    sel.add(new Option("Todo o período", "ALL"));
    sel.value = dashSelectedMonth;

    updateDashMonthNavButtons();
  }

  function updateDashMonthNavButtons() {
    const months = getDashboardMonthsList();
    const prevBtn = document.getElementById("btnDashPrevMonth");
    const nextBtn = document.getElementById("btnDashNextMonth");
    if (!prevBtn || !nextBtn) return;

    if (dashSelectedMonth === "ALL" || months.length <= 1) {
      prevBtn.disabled = true;
      nextBtn.disabled = true;
      return;
    }
    const idx = months.findIndex((m) => m.ym === dashSelectedMonth);
    prevBtn.disabled = idx <= 0;
    nextBtn.disabled = idx === -1 || idx >= months.length - 1;
  }

  const VIEW_TITLES = {
    dashboard: "Visão Geral",
    analytics: "Análise & Faturas",
    transactions: "Extrato",
    intelligence: "Fixos & Memória",
    import: "Planilha & Dados",
  };

  // ==================== DIALOGS NATIVOS (TOP-LAYER + FALLBACKS) ====================
  let supportsDisplayTransition;
  function canTransitionDisplay() {
    if (supportsDisplayTransition !== undefined) return supportsDisplayTransition;
    if (!window.CSS?.supports?.("transition-behavior", "allow-discrete") || !document.body) {
      return false;
    }
    const probe = document.createElement("div");
    probe.style.cssText = "transition: display 1s allow-discrete !important; display: block;";
    document.body.appendChild(probe);
    getComputedStyle(probe).display;
    probe.style.display = "none";
    supportsDisplayTransition = getComputedStyle(probe).display === "block";
    probe.remove();
    return supportsDisplayTransition;
  }

  function supportsTopLayerExit() {
    return Boolean(window.CSS?.supports?.("overlay", "auto") && canTransitionDisplay());
  }

  function openModalDialog(dialog) {
    if (!dialog || dialog.open) return;
    dialog.removeAttribute("data-closing");
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
  }

  async function closeModalDialog(dialog) {
    if (!dialog || !dialog.open) return;
    if (!supportsTopLayerExit()) {
      dialog.setAttribute("data-closing", "");
      const animations = typeof dialog.getAnimations === "function" ? dialog.getAnimations({ subtree: true }) : [];
      if (animations.length > 0) {
        await Promise.race([
          Promise.allSettled(animations.map((a) => a.finished)),
          new Promise((r) => setTimeout(r, 400)),
        ]);
      }
      if (!dialog.hasAttribute("data-closing")) return;
      dialog.removeAttribute("data-closing");
    }
    if (typeof dialog.close === "function") {
      dialog.close();
    } else {
      dialog.removeAttribute("open");
    }
  }

  function setupModalDialogs() {
    const dialogs = document.querySelectorAll("dialog.app-dialog");
    const hasClosedBy = "closedBy" in HTMLDialogElement.prototype;

    dialogs.forEach((dialog) => {
      dialog.addEventListener("cancel", (event) => {
        if (event.cancelable) {
          event.preventDefault();
          closeModalDialog(dialog);
        }
      });

      dialog.addEventListener("close", () => {
        dialog.returnValue = "";
        dialog.removeAttribute("data-closing");
      });

      if (!hasClosedBy && dialog.getAttribute("closedby") === "any") {
        let pressedOutside = false;
        const isOutside = (e) => {
          const r = dialog.getBoundingClientRect();
          return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
        };
        dialog.addEventListener("pointerdown", (e) => {
          pressedOutside = isOutside(e);
        });
        dialog.addEventListener("pointerup", (e) => {
          if (pressedOutside && isOutside(e)) closeModalDialog(dialog);
        });
      }
    });
  }

  // ==================== MOBILE NAVIGATION DRAWER (SCROLL SNAP) ====================
  let closeMobileDrawerFn = () => {};

  function setupMobileDrawer() {
    const drawer = document.getElementById("mobileNavDrawer");
    const openBtn = document.getElementById("btnOpenMobileNav");
    const closeBtn = document.getElementById("btnCloseMobileNav");
    if (!drawer || !openBtn || !closeBtn) return;

    const scroller = drawer.querySelector(".nav-drawer-scroller");
    const sheet = drawer.querySelector(".nav-drawer-sheet");
    if (!scroller || !sheet) return;

    let isOpening = false;

    async function openDrawer() {
      if (drawer.open) return;
      isOpening = true;
      drawer.showModal();
      if (!window.CSS?.supports?.("scroll-initial-target", "nearest")) {
        scroller.scrollTo({ left: scroller.offsetWidth, behavior: "instant" });
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      }
      scroller.scrollTo({ left: 0, behavior: "auto" });
      setTimeout(() => { isOpening = false; }, 450);
    }

    function closeDrawer() {
      if (!drawer.open) return;
      isOpening = false;
      scroller.scrollTo({ left: scroller.offsetWidth, behavior: "auto" });
    }
    closeMobileDrawerFn = closeDrawer;

    if (!window.CSS?.supports?.("animation-timeline: scroll()")) {
      scroller.addEventListener("scroll", () => {
        const w = sheet.offsetWidth || 1;
        const ratio = Math.max(0, Math.min(1, 1 - scroller.scrollLeft / w));
        drawer.style.setProperty("--drawer-backdrop", String(ratio));
      });
    }

    const visibleThreshold = Math.min(0.05, 1 / Math.max(320, window.innerWidth));
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[entries.length - 1];
        if (!entry) return;
        if (entry.intersectionRatio >= 0.99 && drawer.open) {
          isOpening = false;
          openBtn.setAttribute("aria-expanded", "true");
        } else if (!isOpening && entry.intersectionRatio < visibleThreshold && drawer.open) {
          drawer.close();
          openBtn.setAttribute("aria-expanded", "false");
        }
      },
      { root: drawer, threshold: [visibleThreshold, 0.99] }
    );
    observer.observe(sheet);

    openBtn.addEventListener("click", openDrawer);
    closeBtn.addEventListener("click", closeDrawer);
    drawer.addEventListener("click", (event) => {
      if (!sheet.contains(event.target)) closeDrawer();
    });
    drawer.addEventListener("cancel", (event) => {
      if (event.cancelable) {
        event.preventDefault();
        closeDrawer();
      }
    });
  }

  function switchView(viewName) {
    const applyDomUpdate = () => {
      currentView = viewName;
      document.querySelectorAll(".nav-item").forEach((btn) => {
        const active = btn.dataset.view === viewName;
        btn.classList.toggle("active", active);
        if (active) btn.setAttribute("aria-current", "page");
        else btn.removeAttribute("aria-current");
      });
      document.querySelectorAll(".view").forEach((sec) => {
        sec.classList.toggle("active", sec.id === `view-${viewName}`);
      });
      const mobileTitle = document.getElementById("mobileTopTitle");
      if (mobileTitle) mobileTitle.textContent = VIEW_TITLES[viewName] || "Financeiro";
      renderAll();
    };

    const focusViewHeading = () => {
      const heading = document.querySelector(`#view-${viewName} .view-header h1`);
      if (heading) heading.focus({ preventScroll: true });
    };

    closeMobileDrawerFn();

    if (typeof document.startViewTransition === "function") {
      const transition = document.startViewTransition(applyDomUpdate);
      transition.finished.finally(focusViewHeading);
    } else {
      applyDomUpdate();
      focusViewHeading();
    }
  }

  function renderAll() {
    if (!state) return;
    renderStorageStatus();

    const detCount = state.detected_recurrings.length;
    ["navDetectedBadge", "mobileDetectedBadge"].forEach((id) => {
      const badge = document.getElementById(id);
      if (!badge) return;
      badge.textContent = String(detCount);
      badge.classList.toggle("hidden", detCount === 0);
    });

    renderDashboard();
    renderAnalytics();
    renderExtrato();
    renderIntelligence();
  }

  function renderStorageStatus() {
    const settings = state.storage_settings || { storage_mode: "excel", excel_path: "", excel_sheet_name: "Lançamentos" };
    const st = state.storage_status || { mode: "sqlite", connected: true, error: null, backup_dir: "" };
    const isCloud = Boolean(state.cloud_mode);

    const subText = isCloud
      ? "AWS Privado • SQLite"
      : st.mode === "excel"
        ? `Planilha • ${settings.excel_sheet_name}`
        : "127.0.0.1 • SQLite Local";
    document.getElementById("sidebarStorageSub").textContent = subText;
    const mobSub = document.getElementById("mobileStorageSub");
    if (mobSub) mobSub.textContent = subText;
    document.getElementById("sidebarStatusDot").classList.toggle("warn", !st.connected);
    document.getElementById("sidebarStatusText").textContent = st.connected
      ? isCloud
        ? `AWS Privado (${state.transactions.length})`
        : st.mode === "excel"
          ? `Excel conectado (${state.transactions.length})`
          : `SQLite local (${state.transactions.length})`
      : "Planilha desconectada";

    // Banner global se houver problema de conexão/lock na planilha
    const banner = document.getElementById("storageAlertBanner");
    if (st.mode === "excel" && !st.connected) {
      document.getElementById("storageAlertTitle").textContent = "Atenção na Planilha Excel";
      document.getElementById("storageAlertMsg").textContent = st.error || "Não foi possível acessar o arquivo .xlsx.";
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }

    // Campos da aba Planilha & Dados (só preenche se não estiver editando no foco)
    const modeSel = document.getElementById("storageModeSelect");
    const sheetInput = document.getElementById("storageSheetInput");
    const pathInput = document.getElementById("storageExcelPathInput");
    if (document.activeElement !== modeSel) modeSel.value = settings.storage_mode;
    if (document.activeElement !== sheetInput) sheetInput.value = settings.excel_sheet_name;
    if (document.activeElement !== pathInput) pathInput.value = settings.excel_path;

    document.getElementById("storageBadgeMode").textContent =
      st.mode === "excel" ? `Modo Excel (${settings.excel_sheet_name})` : "Modo SQLite Local";

    const details = document.getElementById("storageConnectionDetails");
    if (isCloud) {
      document.getElementById("storageBadgeMode").textContent = "AWS Privado • SQLite";
      details.className = "storage-status-box ok";
      const s3Txt = state.s3_backup_bucket ? ` • Backup diário S3: s3://${state.s3_backup_bucket}` : "";
      details.textContent = `✓ Rodando na sua rede privada AWS (${state.transactions.length} lançamentos em EBS criptografado${s3Txt}). Use a área abaixo para importar sua planilha .xlsx ou clique em "Exportar Excel (.xlsx)" na barra lateral.`;
      document.getElementById("storageSettingsForm").querySelectorAll("select, input, button[type='submit']").forEach((el) => {
        el.disabled = true;
      });
    } else if (st.mode === "excel") {
      if (st.connected) {
        details.className = "storage-status-box ok";
        details.textContent = `✓ Conectado à aba "${settings.excel_sheet_name}" (${state.transactions.length} lançamentos • ${state.categories.length} categorias • fechamento dia ${state.billing_config.closing_day}). Backups em: ${st.backup_dir}`;
      } else {
        details.className = "storage-status-box err";
        details.textContent = `✕ ${st.error}`;
      }
    } else {
      details.className = "storage-status-box ok";
      details.textContent = `✓ Usando banco SQLite local (${state.transactions.length} lançamentos).`;
    }

    const showCreateTemplate = st.mode === "excel" && !st.connected && (st.error || "").includes("não encontrada");
    document.getElementById("btnCreateTemplateExcel").classList.toggle("hidden", !showCreateTemplate);
    document.getElementById("sqliteOnlyActions").classList.toggle("hidden", st.mode === "excel");
    document.getElementById("btnEmptyDemo").classList.toggle("hidden", st.mode === "excel");
    document.getElementById("dbPathDisplay").textContent =
      `Config/Memória: ${state.db_path}\nBackups Excel: ${st.backup_dir || "-"}`;
    const catHintEl = document.getElementById("importCatCountHint");
    if (catHintEl) {
      catHintEl.textContent = `${state.categories.length} categorias da aba Listas ("Receita" = entrada)`;
    }
  }

  // ==================== DASHBOARD ====================
  function getCreditInvoiceYm(tx) {
    if (tx.invoice_ym && tx.invoice_ym.length === 7) {
      return tx.invoice_ym;
    }
    // Regra exata da planilha: DAY < closing_day -> mesmo mês; DAY >= closing_day -> mês seguinte
    const closingDay = state?.billing_config?.closing_day || 4;
    const parts = (tx.tx_date || "").slice(0, 10).split("-");
    if (parts.length !== 3) return (tx.tx_date || "").slice(0, 7);
    let y = Number(parts[0]);
    let m = Number(parts[1]);
    const d = Number(parts[2]);
    if (d >= closingDay) {
      m += 1;
      if (m > 12) {
        m = 1;
        y += 1;
      }
    }
    return `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}`;
  }

  function getDashMonthTransactions() {
    return state.transactions.filter((tx) => {
      if (tx.status !== "CONFIRMED") return false;
      if (!dashSelectedMonth || dashSelectedMonth === "ALL") return true;
      return (tx.tx_date || "").startsWith(dashSelectedMonth);
    });
  }

  function syncScopeAndInspectorButtons() {
    document.querySelectorAll("#dashScopeControl .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.scope === dashScope);
    });
    document.querySelectorAll("#dashInspectorModeControl .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.mode === dashInspectorMode);
    });
    document.getElementById("kpiAccountJump")?.classList.toggle("active-scope", dashScope === "all");
    document.getElementById("kpiCreditJump")?.classList.toggle("active-scope", dashScope === "credito");
    document.getElementById("splitBtnConta")?.classList.toggle("active", dashScope === "conta");
    document.getElementById("splitBtnCredito")?.classList.toggle("credit-active", dashScope === "credito");
  }

  function renderDashboard() {
    const hasAnyTx = state.transactions.length > 0;
    document.getElementById("dashEmptyCard").classList.toggle("hidden", hasAnyTx);
    document.getElementById("dashContent").classList.toggle("hidden", !hasAnyTx);
    if (!hasAnyTx) return;

    const months = getDashboardMonthsList();
    const currentMonthObj = months.find((m) => m.ym === dashSelectedMonth);

    const monthList = getDashMonthTransactions();
    const monthsWithCredit = getMonthsWithDetailedCredit();
    const incomes = monthList.filter((t) => isIncomeTx(t));
    const rawExpenses = monthList.filter((t) => !isIncomeTx(t));
    // Pagamento de fatura do mês anterior ("Fatura Crédito") entra no fluxo da Conta,
    // mas é desconsiderado de "Saídas (Tudo)" nos meses que já detalham compras no Crédito (regra Nubank).
    const excludedInvoicePayments = rawExpenses.filter(
      (t) => isInvoicePaymentTx(t) && monthsWithCredit.has((t.tx_date || "").slice(0, 7))
    );
    const excludedInvoiceCents = excludedInvoicePayments.reduce((a, t) => a + t.amount_cents, 0);
    const excludedInvoiceIds = new Set(excludedInvoicePayments.map((t) => t.id));

    const allExpenses = rawExpenses.filter((t) => !excludedInvoiceIds.has(t.id));
    const accountExpenses = rawExpenses.filter((t) => !isCreditPayment(t.payment_method));
    const accountExclInvoiceCents = allExpenses
      .filter((t) => !isCreditPayment(t.payment_method))
      .reduce((a, t) => a + t.amount_cents, 0);
    const creditExpenses = allExpenses.filter((t) => isCreditPayment(t.payment_method));

    const incomeCents = incomes.reduce((a, t) => a + t.amount_cents, 0);
    const accountCents = accountExpenses.reduce((a, t) => a + t.amount_cents, 0);
    const creditCents = creditExpenses.reduce((a, t) => a + t.amount_cents, 0);
    const totalExpenseCents = accountExclInvoiceCents + creditCents;

    const accountNetCents = incomeCents - accountCents;
    const totalNetCents = incomeCents - totalExpenseCents;

    // Faturas de destino das compras de crédito do mês (ex.: compras de Dez/26 -> Fatura Jan/27)
    const creditDestYms = Array.from(new Set(creditExpenses.map((t) => getCreditInvoiceYm(t)))).sort();
    const creditDestLabel = creditDestYms.length
      ? creditDestYms.map((ym) => formatYmShort(ym)).join(", ")
      : "";
    const inv = state.invoice;
    const dueStr = String(inv.due_day).padStart(2, "0");

    const scopeLabelMap = {
      all: "Saídas do Mês (Conta + Crédito)",
      conta: "À Vista (Conta)",
      credito: "Cartão de Crédito",
    };

    document.getElementById("dashHeaderSubtitle").textContent =
      dashSelectedMonth === "ALL" || !currentMonthObj
        ? `Consolidado geral • ${scopeLabelMap[dashScope]} • ${state.transactions.length} lançamentos`
        : `${currentMonthObj.full_label} • Visualizando: ${scopeLabelMap[dashScope]}`;

    // KPI 1: Entradas (Receita)
    document.getElementById("kpiGanhosVal").textContent = privacyMode ? "R$ •••••" : `+${formatBRL(incomeCents)}`;
    document.getElementById("kpiGanhosSub").textContent =
      incomes.length > 0
        ? `${incomes.length} entrada(s) • ver detalhes`
        : "Nenhuma receita neste período";

    // KPI 2: Saídas Totais (Conta sem pgto. de fatura + Cartão de Crédito, estilo Nubank)
    document.getElementById("kpiAccountVal").textContent = formatBRL(totalExpenseCents);
    const totalAvg = allExpenses.length ? Math.round(totalExpenseCents / allExpenses.length) : 0;
    document.getElementById("kpiAccountSub").textContent =
      allExpenses.length > 0
        ? creditCents > 0
          ? `${allExpenses.length} saída(s) • Pix/Déb ${formatBRL(accountExclInvoiceCents)}`
          : `${allExpenses.length} saída(s) • ticket ${formatBRL(totalAvg)}`
        : "Sem saídas no período";

    // KPI 3: Gastos no Cartão de Crédito (separado!)
    document.getElementById("kpiCreditTitle").textContent =
      dashSelectedMonth !== "ALL" && currentMonthObj
        ? `CRÉDITO • ${currentMonthObj.short_label.toUpperCase()}`
        : "CRÉDITO";
    document.getElementById("kpiCreditVal").textContent = formatBRL(creditCents);
    if (creditExpenses.length > 0) {
      document.getElementById("kpiCreditSub").textContent = creditDestLabel
        ? `${creditExpenses.length}x → Fat. ${creditDestLabel}`
        : `${creditExpenses.length} compra(s)`;
    } else {
      document.getElementById("kpiCreditSub").textContent =
        `Sem compras • fecha dia ${String(inv.closing_day).padStart(2, "0")}`;
    }

    // Hero Saldo do Mês / Total (padrão Nubank: Entradas - Saídas Totais; em "conta", mostra só à vista)
    const isAllPeriod = dashSelectedMonth === "ALL" || !currentMonthObj;
    const activeNetCents = dashScope === "conta" ? accountNetCents : totalNetCents;
    document.getElementById("kpiSaldoLabel").textContent = isAllPeriod
      ? dashScope === "conta"
        ? "SALDO EM CONTA (À VISTA)"
        : "SALDO TOTAL (ENTRADAS − SAÍDAS)"
      : dashScope === "conta"
        ? "SALDO EM CONTA (À VISTA)"
        : "SALDO DO MÊS (ENTRADAS − SAÍDAS)";
    const saldoEl = document.getElementById("kpiSaldoVal");
    const saldoPrefix = activeNetCents > 0 ? "+" : activeNetCents < 0 ? "-" : "";
    saldoEl.innerHTML = formatBRLRich(Math.abs(activeNetCents), saldoPrefix);
    saldoEl.classList.toggle("income-text", activeNetCents > 0);
    saldoEl.classList.toggle("expense-text", activeNetCents < 0);

    const savingsPct = incomeCents > 0 ? Math.round((activeNetCents / incomeCents) * 100) : 0;
    const clampedSavings = Math.max(0, Math.min(100, savingsPct));
    const savFill = document.getElementById("heroSavingsFill");
    if (savFill) savFill.style.width = `${clampedSavings}%`;

    if (creditCents > 0) {
      const otherNet = dashScope === "conta" ? totalNetCents : accountNetCents;
      const otherSign = otherNet >= 0 ? "+" : "-";
      const otherLabel = dashScope === "conta" ? "Após crédito" : "Em conta (sem fatura)";
      const econPart = incomeCents > 0 ? ` • Poupança ${savingsPct}%` : "";
      document.getElementById("kpiSaldoSub").textContent =
        `${otherLabel}: ${privacyMode ? "••••" : `${otherSign}${formatBRL(Math.abs(otherNet))}`}${econPart}`;
    } else if (incomeCents > 0) {
      document.getElementById("kpiSaldoSub").textContent = `Taxa de poupança: ${savingsPct}% das entradas`;
    } else {
      document.getElementById("kpiSaldoSub").textContent = "Clique em Raio-X para ver a composição";
    }

    // Comparativo automático com o mês anterior (no escopo ativo!)
    const deltaEl = document.getElementById("heroDeltaBadge");
    if (deltaEl) {
      const curIdx = months.findIndex((m) => m.ym === dashSelectedMonth);
      const prevMonthObj = !isAllPeriod && curIdx > 0 ? months[curIdx - 1] : null;
      if (prevMonthObj) {
        const prevTxs = state.transactions.filter(
          (tx) => tx.status === "CONFIRMED" && !isIncomeTx(tx) && (tx.tx_date || "").startsWith(prevMonthObj.ym)
        );
        const prevScopedCents = prevTxs
          .filter((tx) =>
            dashScope === "conta"
              ? !isCreditPayment(tx.payment_method)
              : dashScope === "credito"
                ? isCreditPayment(tx.payment_method)
                : !(isInvoicePaymentTx(tx) && monthsWithCredit.has((tx.tx_date || "").slice(0, 7)))
          )
          .reduce((a, t) => a + t.amount_cents, 0);
        const curScopedForDelta =
          dashScope === "conta" ? accountCents : dashScope === "credito" ? creditCents : totalExpenseCents;

        if (prevScopedCents > 0) {
          const pctDiff = Math.round(((curScopedForDelta - prevScopedCents) / prevScopedCents) * 100);
          if (pctDiff === 0) {
            deltaEl.textContent = `= gastos de ${prevMonthObj.short_label}`;
            deltaEl.className = "delta-pill neutral";
          } else {
            const arrow = pctDiff < 0 ? "↓" : "↑";
            deltaEl.textContent = `${arrow} ${Math.abs(pctDiff)}% gastos vs ${prevMonthObj.short_label}`;
            deltaEl.className = `delta-pill ${pctDiff < 0 ? "good" : "warn"}`;
          }
          deltaEl.classList.remove("hidden");
        } else if (curScopedForDelta > 0) {
          deltaEl.textContent = `Sem gasto em ${prevMonthObj.short_label}`;
          deltaEl.className = "delta-pill neutral";
          deltaEl.classList.remove("hidden");
        } else {
          deltaEl.classList.add("hidden");
        }
      } else {
        deltaEl.classList.add("hidden");
      }
    }

    // Card Lateral: Fatura do Cartão + Proporção Conta × Crédito (coerente com o mês/período selecionado!)
    const closeStr = String(inv.closing_day).padStart(2, "0");
    document.getElementById("dashInvoiceCycleBadge").textContent = `Fecha dia ${closeStr} • Vence ${dueStr}`;
    const dueThisMonthInv = !isAllPeriod ? inv.invoices_by_ym?.[dashSelectedMonth] : null;

    if (isAllPeriod) {
      document.getElementById("dashHeroInvoiceEyebrow").textContent = "CRÉDITO • TODO O PERÍODO";
      document.getElementById("dashHeroInvoiceVal").innerHTML = formatBRLRich(creditCents);
      document.getElementById("dashHeroInvoiceSub").textContent =
        creditExpenses.length > 0
          ? `${creditExpenses.length} compra(s) no crédito em ${creditDestYms.length} fatura(s)`
          : "Nenhuma compra no cartão no histórico";
    } else if (creditExpenses.length > 0) {
      const singleDest = creditDestYms.length === 1;
      document.getElementById("dashHeroInvoiceEyebrow").textContent = singleDest
        ? `FATURA • ${formatYmShort(creditDestYms[0]).toUpperCase()}`
        : `CRÉDITO EM ${currentMonthObj.short_label.toUpperCase()}`;
      document.getElementById("dashHeroInvoiceVal").innerHTML = formatBRLRich(creditCents);
      document.getElementById("dashHeroInvoiceSub").textContent = singleDest
        ? `${creditExpenses.length} compra(s) em ${currentMonthObj.short_label} → vence dia ${dueStr}/${creditDestYms[0].slice(5, 7)}`
        : `${creditExpenses.length} compra(s) em ${currentMonthObj.short_label} → Faturas ${creditDestLabel}`;
    } else {
      document.getElementById("dashHeroInvoiceEyebrow").textContent =
        `CRÉDITO • ${currentMonthObj.short_label.toUpperCase()}`;
      document.getElementById("dashHeroInvoiceVal").innerHTML = formatBRLRich(0);
      document.getElementById("dashHeroInvoiceSub").textContent =
        dueThisMonthInv && dueThisMonthInv.total_cents > 0
          ? `Sem compras em ${currentMonthObj.short_label} • Fatura vencida no mês: ${formatBRL(dueThisMonthInv.total_cents)}`
          : `Nenhuma compra no cartão em ${currentMonthObj.short_label}`;
    }

    // Faixa visual comparativa Conta (sem fatura anterior) × Crédito
    const splitAccountBase = dashScope === "conta" ? accountCents : accountExclInvoiceCents;
    const splitTotalBase = splitAccountBase + creditCents;
    const contaPct = splitTotalBase > 0 ? Math.round((splitAccountBase / splitTotalBase) * 100) : 0;
    const creditoPct = splitTotalBase > 0 ? 100 - contaPct : 0;
    document.getElementById("splitContaVal").textContent = formatBRL(splitAccountBase);
    document.getElementById("splitContaPct").textContent = `${contaPct}%`;
    document.getElementById("splitCreditoVal").textContent = formatBRL(creditCents);
    document.getElementById("splitCreditoPct").textContent = `${creditoPct}%`;
    document.getElementById("splitBarConta").style.width = splitTotalBase > 0 ? `${contaPct}%` : "50%";
    document.getElementById("splitBarCredito").style.width = splitTotalBase > 0 ? `${creditoPct}%` : "0%";
    const dueTagEl = document.getElementById("splitCreditoDueTag");
    if (!isAllPeriod && creditExpenses.length > 0 && creditDestLabel) {
      dueTagEl.textContent = `Fat. ${creditDestLabel}`;
      dueTagEl.classList.remove("hidden");
    } else {
      dueTagEl.classList.add("hidden");
    }

    // Escopo ativo para Donut, Categorias, Detalhamento, Meios, 7 Dias e Lista
    const scopedExpenses =
      dashScope === "conta" ? accountExpenses : dashScope === "credito" ? creditExpenses : allExpenses;
    const scopedExpenseCents = scopedExpenses.reduce((a, t) => a + t.amount_cents, 0);

    // Agrupamento por categoria, meio e cartão respeitando o escopo ativo
    const catTotals = {};
    const catCounts = {};
    const payTotals = {};
    const cardTotals = {};
    let creditCardSum = 0;

    scopedExpenses.forEach((tx) => {
      catTotals[tx.category] = (catTotals[tx.category] || 0) + tx.amount_cents;
      catCounts[tx.category] = (catCounts[tx.category] || 0) + 1;
      payTotals[tx.payment_method] = (payTotals[tx.payment_method] || 0) + tx.amount_cents;
    });
    allExpenses.forEach((tx) => {
      if (isCreditPayment(tx.payment_method)) {
        const cardName = (tx.bank_name || "").trim() || "Cartão não informado";
        cardTotals[cardName] = (cardTotals[cardName] || 0) + tx.amount_cents;
        creditCardSum += tx.amount_cents;
      }
    });
    const catEntries = Object.entries(catTotals).sort((a, b) => b[1] - a[1]);
    const payEntries = Object.entries(payTotals).sort((a, b) => b[1] - a[1]);
    const cardEntries = Object.entries(cardTotals).sort((a, b) => b[1] - a[1]);

    if (catEntries.length && (!dashSelectedCategory || !catTotals[dashSelectedCategory])) {
      dashSelectedCategory = catEntries[0][0];
    } else if (!catEntries.length) {
      dashSelectedCategory = null;
    }

    document.getElementById("dashExplorerHeading").textContent =
      `Categorias & Orçamento • ${scopeLabelMap[dashScope]}`;
    document.getElementById("dashCatSub").textContent =
      scopedExpenses.length > 0
        ? dashScope === "credito" && creditDestLabel && !isAllPeriod
          ? `${scopedExpenses.length} compra(s) no crédito em ${catEntries.length} categoria(s) • Destino: Fatura ${creditDestLabel} (paga dia ${dueStr})`
          : dashScope === "all" && excludedInvoiceCents > 0
            ? `${scopedExpenses.length} saída(s) em ${catEntries.length} categoria(s) • Pgto. de fatura anterior (${formatBRL(excludedInvoiceCents)}) desconsiderado p/ evitar duplicidade`
            : `${scopedExpenses.length} gasto(s) em ${catEntries.length} categoria(s) — clique em qualquer categoria para auditar e editar`
        : dashScope === "credito"
          ? "Nenhuma compra no cartão de crédito registrada neste período"
          : "Sem gastos registrados neste período";

    document.getElementById("donutTotalLabel").textContent =
      dashScope === "conta"
        ? isAllPeriod ? "SAÍDAS À VISTA (CONTA)" : "SAÍDAS À VISTA (CONTA)"
        : dashScope === "credito"
          ? "SAÍDAS NO CRÉDITO"
          : isAllPeriod ? "SAÍDAS TOTAIS" : "SAÍDAS DO MÊS (TUDO)";
    document.getElementById("donutTotalVal").textContent = formatBRL(scopedExpenseCents);

    // Resumo global de Orçamento Mensal (sempre explícito que acompanha Conta + Crédito do mês)
    const budgetsMap = state.category_budgets || {};
    const allMonthCatTotals = {};
    allExpenses.forEach((tx) => {
      allMonthCatTotals[tx.category] = (allMonthCatTotals[tx.category] || 0) + tx.amount_cents;
    });
    const budgetSummaryEl = document.getElementById("dashBudgetSummary");
    const budgetedKeys = Object.keys(budgetsMap).filter((k) => budgetsMap[k] > 0);
    if (budgetSummaryEl && budgetedKeys.length > 0 && !isAllPeriod) {
      const totalBudgetLimit = budgetedKeys.reduce((a, k) => a + budgetsMap[k], 0);
      const totalBudgetSpent = budgetedKeys.reduce((a, k) => a + (allMonthCatTotals[k] || 0), 0);
      const budgetPct = totalBudgetLimit > 0 ? Math.round((totalBudgetSpent / totalBudgetLimit) * 100) : 0;
      const barColor = budgetPct >= 100 ? "var(--danger)" : budgetPct >= 80 ? "var(--warning)" : "var(--success)";
      const overCount = budgetedKeys.filter((k) => (allMonthCatTotals[k] || 0) > budgetsMap[k]).length;
      const overNote = overCount > 0 ? ` • ${overCount} acima do teto` : " • dentro do plano";
      budgetSummaryEl.innerHTML = `
        <div class="budget-overview-meta">
          <strong>🎯 Orçamento do mês • Conta + Crédito (${budgetedKeys.length} meta${budgetedKeys.length > 1 ? "s" : ""}):</strong>
          <span class="tnum">${formatBRL(totalBudgetSpent)} de ${formatBRL(totalBudgetLimit)} (<strong>${budgetPct}%</strong>${overNote})</span>
        </div>
        <div class="budget-overview-bar">
          <div class="budget-overview-fill" style="width:${Math.min(100, budgetPct)}%; background:${barColor}"></div>
        </div>
      `;
      budgetSummaryEl.classList.remove("hidden");
    } else if (budgetSummaryEl) {
      budgetSummaryEl.classList.add("hidden");
    }

    syncScopeAndInspectorButtons();
    renderDonutAndCategories(catEntries, catCounts, scopedExpenseCents, incomes, incomeCents, allMonthCatTotals);
    renderCategoryInspector(
      catEntries,
      scopedExpenses,
      incomes,
      accountCents,
      accountExclInvoiceCents,
      creditCents,
      excludedInvoiceCents,
      creditDestLabel,
      currentMonthObj
    );

    const payCardSubEl = document.getElementById("dashPaymentCardSub");
    if (payCardSubEl) {
      payCardSubEl.textContent = `Escopo: ${scopeLabelMap[dashScope]}`;
    }

    const payListEl = document.getElementById("dashPaymentBreakdown");
    if (!payEntries.length) {
      payListEl.innerHTML = `<p class="card-note">Sem gastos registrados neste escopo.</p>`;
    } else {
      payListEl.innerHTML = payEntries
        .map(([payId, cents]) => {
          const pct = scopedExpenseCents > 0 ? Math.round((cents / scopedExpenseCents) * 100) : 0;
          return `
            <div class="pay-row">
              <span>${escapeHtml(paymentMeta(payId).label)} <span class="card-sub">(${pct}%)</span></span>
              <strong class="accent tnum">${formatBRL(cents)}</strong>
            </div>
          `;
        })
        .join("");
    }

    const cardListEl = document.getElementById("dashCardBreakdown");
    if (!cardEntries.length) {
      cardListEl.innerHTML = `<p class="card-note">Sem compras no crédito neste período.</p>`;
    } else {
      cardListEl.innerHTML = cardEntries
        .map(([cardName, cents]) => {
          const pct = creditCardSum > 0 ? Math.round((cents / creditCardSum) * 100) : 0;
          return `
            <div class="pay-row">
              <span>${escapeHtml(cardName)} <span class="card-sub">(${pct}%)</span></span>
              <strong class="tnum">${formatBRL(cents)}</strong>
            </div>
          `;
        })
        .join("");
    }

    render7DayBars(scopedExpenses, currentMonthObj);

    // No escopo Cartão de Crédito não existem receitas; oculta o botão Receitas para evitar estado vazio enganoso
    const incomeTypeBtn = document.querySelector('#dashTxTypeControl .seg-btn[data-txtype="INCOME"]');
    if (incomeTypeBtn) {
      const hideIncBtn = dashScope === "credito";
      incomeTypeBtn.classList.toggle("hidden", hideIncBtn);
      if (hideIncBtn && dashTxType === "INCOME") {
        dashTxType = "ALL";
        document.querySelectorAll("#dashTxTypeControl .seg-btn").forEach((b) =>
          b.classList.toggle("active", b.dataset.txtype === "ALL")
        );
      }
    }

    // Lista completa de lançamentos do período filtrada pelo escopo ativo (Saídas Tudo / Conta / Crédito)
    let scopedList =
      dashScope === "credito"
        ? creditExpenses
        : dashScope === "conta"
          ? [...incomes, ...accountExpenses]
          : [...incomes, ...allExpenses];

    let displayList = scopedList.filter((tx) => {
      if (dashTxType === "EXPENSE") return !isIncomeTx(tx);
      if (dashTxType === "INCOME") return isIncomeTx(tx);
      return true;
    });
    displayList = [...displayList].sort((a, b) => {
      if (dashTxSort === "amount_desc") {
        return b.amount_cents - a.amount_cents || b.tx_date.localeCompare(a.tx_date);
      }
      return b.tx_date.localeCompare(a.tx_date) || b.amount_cents - a.amount_cents;
    });

    document.getElementById("dashRecentTitle").textContent =
      dashSelectedMonth === "ALL" || !currentMonthObj
        ? `Lançamentos • ${scopeLabelMap[dashScope]} (${displayList.length})`
        : `${scopeLabelMap[dashScope]} — ${currentMonthObj.full_label} (${displayList.length})`;

    const recentContainer = document.getElementById("dashRecentList");
    const listFooter = document.getElementById("dashListFooter");
    const expandBtn = document.getElementById("btnDashExpandAll");
    const visibleList = dashShowAllRecent ? displayList : displayList.slice(0, 10);

    if (!displayList.length) {
      recentContainer.innerHTML = `<p class="card-note">Sem lançamentos registrados com este filtro.</p>`;
      if (listFooter) listFooter.classList.add("hidden");
    } else {
      if (dashTxSort === "date_desc") {
        // Agrupado por data (estilo extrato bancário moderno)
        const groups = new Map();
        visibleList.forEach((tx) => {
          const dayKey = (tx.tx_date || "").slice(0, 10);
          if (!groups.has(dayKey)) groups.set(dayKey, []);
          groups.get(dayKey).push(tx);
        });
        const chunks = [];
        groups.forEach((items, dayIso) => {
          const dayExp = items.filter((t) => !isIncomeTx(t)).reduce((a, t) => a + t.amount_cents, 0);
          const dayInc = items.filter((t) => isIncomeTx(t)).reduce((a, t) => a + t.amount_cents, 0);
          const dayTag =
            dayIso === state.today ? `Hoje • ${formatDateBR(dayIso)}` : formatDateBR(dayIso);
          const sumTxt =
            dayExp > 0 && dayInc > 0
              ? `+${formatBRL(dayInc)} / -${formatBRL(dayExp)}`
              : dayInc > 0
                ? `+${formatBRL(dayInc)}`
                : `-${formatBRL(dayExp)}`;
          chunks.push(
            `<div class="day-group-header"><span>${escapeHtml(dayTag)}</span><span class="tnum">${sumTxt}</span></div>`
          );
          items.forEach((tx) => chunks.push(buildTxRowHtml(tx)));
        });
        recentContainer.innerHTML = chunks.join("");
      } else {
        recentContainer.innerHTML = visibleList.map((tx) => buildTxRowHtml(tx)).join("");
      }

      recentContainer.querySelectorAll(".tx-row").forEach((el) => {
        el.addEventListener("click", () => openEditTxModal(el.dataset.txId));
      });

      if (listFooter && expandBtn) {
        if (displayList.length > 10) {
          expandBtn.textContent = dashShowAllRecent
            ? "Recolher para os 10 recentes"
            : `Mostrar todos os ${displayList.length} lançamentos`;
          listFooter.classList.remove("hidden");
        } else {
          listFooter.classList.add("hidden");
        }
      }
    }
  }

  const WEEKDAY_SHORT_PT = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"];

  function buildScoped7DayBars(scopedExpenses, currentMonthObj) {
    let anchorIso = state.anchor_date || state.today;
    if (dashSelectedMonth && dashSelectedMonth !== "ALL") {
      if (scopedExpenses.length > 0) {
        anchorIso = scopedExpenses.reduce((maxD, t) => (t.tx_date > maxD ? t.tx_date : maxD), scopedExpenses[0].tx_date).slice(0, 10);
      } else if (currentMonthObj) {
        const lastDay = new Date(currentMonthObj.year, currentMonthObj.month, 0).getDate();
        anchorIso = `${String(currentMonthObj.year).padStart(4, "0")}-${String(currentMonthObj.month).padStart(2, "0")}-${String(lastDay).padStart(2, "0")}`;
      }
    }
    const [ay, am, ad] = anchorIso.split("-").map(Number);
    const anchorDate = new Date(Date.UTC(ay, am - 1, ad));
    const bars = [];
    for (let ago = 6; ago >= 0; ago--) {
      const d = new Date(anchorDate.getTime() - ago * 86400000);
      const y = d.getUTCFullYear();
      const m = d.getUTCMonth() + 1;
      const day = d.getUTCDate();
      const iso = `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
      const daySum = scopedExpenses
        .filter((tx) => (tx.tx_date || "").slice(0, 10) === iso)
        .reduce((a, t) => a + t.amount_cents, 0);
      bars.push({
        iso_date: iso,
        day_label: `${String(day).padStart(2, "0")}/${String(m).padStart(2, "0")}`,
        full_label: `${WEEKDAY_SHORT_PT[d.getUTCDay()]}, ${String(day).padStart(2, "0")} de ${MONTH_SHORT_PT[m - 1]}`,
        total_cents: daySum,
      });
    }
    return bars;
  }

  let cached7dBars = [];
  function render7DayBars(scopedExpenses = null, currentMonthObj = null) {
    const bars = scopedExpenses ? buildScoped7DayBars(scopedExpenses, currentMonthObj) : cached7dBars.length ? cached7dBars : (state.bars_7d || []);
    cached7dBars = bars;
    const maxVal = Math.max(1, ...bars.map((b) => b.total_cents));
    if (selected7dIndex >= bars.length) selected7dIndex = Math.max(0, bars.length - 1);

    const activeBar = bars[selected7dIndex];
    if (activeBar) {
      const scopeTag = dashScope === "conta" ? "Conta" : dashScope === "credito" ? "Crédito" : "Consolidado";
      document.getElementById("weeklySelectedLabel").textContent = `${activeBar.full_label} • ${scopeTag}`;
      document.getElementById("weeklySelectedValue").textContent = formatBRL(activeBar.total_cents);
    }

    const container = document.getElementById("chart7Days");
    container.innerHTML = bars
      .map((bar, idx) => {
        const pct = bar.total_cents === 0 ? 6 : Math.max(12, Math.round((bar.total_cents / maxVal) * 100));
        const cls = ["bar-col", idx === selected7dIndex ? "selected" : "", bar.total_cents === 0 ? "zero" : ""]
          .filter(Boolean)
          .join(" ");
        return `
          <div class="${cls}" data-idx="${idx}" title="${escapeHtml(bar.full_label)}: ${formatBRL(bar.total_cents)}">
            <div class="bar-track">
              <div class="bar-fill" style="height:${pct}%"></div>
            </div>
            <span class="bar-day-label">${escapeHtml(bar.day_label)}</span>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll(".bar-col").forEach((el) => {
      el.addEventListener("click", () => {
        selected7dIndex = Number(el.dataset.idx);
        render7DayBars();
      });
    });
  }

  function renderDonutAndCategories(catEntries, catCounts, totalCents, incomes, incomeCents, allMonthCatTotals = {}) {
    const svg = document.getElementById("donutSvg");
    const listEl = document.getElementById("dashCategoryList");
    const budgetsMap = state?.category_budgets || {};
    document.getElementById("donutCatCount").textContent = String(catEntries.length);

    const radius = 68;
    const circumference = 2 * Math.PI * radius;

    if (!catEntries.length || totalCents <= 0) {
      svg.innerHTML = `<circle cx="90" cy="90" r="${radius}" fill="none" stroke="var(--surface-alt)" stroke-width="18"></circle>`;
    } else {
      let offset = 0;
      const gap = catEntries.length > 1 ? 4 : 0;
      const highlightActive = dashInspectorMode === "category" && dashSelectedCategory;
      const circles = catEntries
        .map(([catId, cents]) => {
          const meta = categoryMeta(catId);
          const ratio = cents / totalCents;
          const length = Math.max(2, ratio * circumference - gap);
          const isSel = highlightActive && dashSelectedCategory === catId;
          const dimmed = highlightActive && !isSel ? "dimmed" : "";
          const strokeW = isSel ? 21 : 17;
          const circle = `
            <circle class="donut-slice ${dimmed}" data-cat="${escapeHtml(catId)}"
              cx="90" cy="90" r="${radius}" fill="none"
              stroke="${meta.color}" stroke-width="${strokeW}" stroke-linecap="round"
              stroke-dasharray="${length} ${circumference}"
              stroke-dashoffset="${-offset}"
              transform="rotate(-90 90 90)">
              <title>${escapeHtml(meta.label)}: ${formatBRL(cents)}</title>
            </circle>`;
          offset += ratio * circumference;
          return circle;
        })
        .join("");
      svg.innerHTML = circles;

      svg.querySelectorAll(".donut-slice").forEach((slice) => {
        slice.addEventListener("click", () => {
          dashSelectedCategory = slice.dataset.cat;
          dashInspectorMode = "category";
          renderDashboard();
        });
      });
    }

    const catHtml = catEntries.length
      ? catEntries
          .map(([catId, cents]) => {
            const meta = categoryMeta(catId);
            const pctRaw = totalCents > 0 ? (cents / totalCents) * 100 : 0;
            const pctStr = pctRaw > 0 && pctRaw < 10 ? pctRaw.toFixed(1).replace(".", ",") : String(Math.round(pctRaw));
            const isSel = dashInspectorMode === "category" && dashSelectedCategory === catId;

            const limitCents = dashSelectedMonth !== "ALL" ? Number(budgetsMap[catId] || 0) : 0;
            const spentForBudget = Number(allMonthCatTotals[catId] ?? cents);
            let barWidth = Math.max(3, Math.round(pctRaw));
            let barColor = meta.color;
            let budgetLineHtml = "";

            if (limitCents > 0) {
              const bPct = Math.round((spentForBudget / limitCents) * 100);
              barWidth = Math.min(100, Math.max(4, bPct));
              const bCls = bPct >= 100 ? "budget-over" : bPct >= 80 ? "budget-warn" : "budget-ok";
              barColor = bPct >= 100 ? "var(--danger)" : bPct >= 80 ? "var(--warning)" : "var(--success)";
              const rem = limitCents - spentForBudget;
              const statusTxt =
                rem < 0
                  ? `Estourou ${formatBRL(Math.abs(rem))} (${bPct}%)`
                  : `Restam ${formatBRL(rem)} • ${bPct}% da meta`;
              const metaLeftTxt =
                dashScope !== "all" && spentForBudget !== cents
                  ? `Meta: ${formatBRL(limitCents)} • Total mês: ${formatBRL(spentForBudget)}`
                  : `Meta: ${formatBRL(limitCents)}`;
              budgetLineHtml = `<div class="cat-budget-sub ${bCls}"><span>${metaLeftTxt}</span><span>${statusTxt}</span></div>`;
            }

            return `
              <div class="cat-bar-item interactive ${isSel ? "selected" : ""}" data-cat="${escapeHtml(catId)}">
                <div class="cat-bar-top">
                  <div class="cat-dot-name">
                    <span class="cat-dot" style="background:${meta.color}"></span>
                    <span>${escapeHtml(meta.label)}</span>
                    <span class="cat-count-pill">${catCounts[catId] || 0}x</span>
                    <span class="card-sub">${pctStr}%</span>
                  </div>
                  <strong class="tnum">${formatBRL(cents)} ›</strong>
                </div>
                <div class="cat-progress-bg">
                  <div class="cat-progress-fill" style="width:${barWidth}%; background:${barColor}"></div>
                </div>
                ${budgetLineHtml}
              </div>
            `;
          })
          .join("")
      : `<p class="card-note">Sem gastos categorizados neste período.</p>`;

    const incomeRowSelected = dashInspectorMode === "income";
    const incomeRowHtml =
      incomes.length > 0 && dashScope !== "credito"
        ? `
          <div class="cat-bar-item interactive income-cat-row ${incomeRowSelected ? "selected" : ""}" data-cat="__INCOME__">
            <div class="cat-bar-top">
              <div class="cat-dot-name">
                <span class="cat-dot" style="background:#34D399"></span>
                <span>Ganhos (Receita)</span>
                <span class="cat-count-pill">${incomes.length}x</span>
              </div>
              <strong class="tnum income-text">+${formatBRL(incomeCents)} ›</strong>
            </div>
          </div>
        `
        : "";

    listEl.innerHTML = catHtml + incomeRowHtml;

    listEl.querySelectorAll(".cat-bar-item.interactive").forEach((el) => {
      el.addEventListener("click", () => {
        if (el.dataset.cat === "__INCOME__") {
          dashInspectorMode = "income";
        } else {
          dashSelectedCategory = el.dataset.cat;
          dashInspectorMode = "category";
        }
        renderDashboard();
      });
    });
  }

  function buildInspectorItemHtml(tx, baseTotalCents, showCategoryBadge = false) {
    const cat = categoryMeta(tx.category);
    const pay = paymentMeta(tx.payment_method);
    const income = isIncomeTx(tx);
    const pct = baseTotalCents > 0 ? Math.round((tx.amount_cents / baseTotalCents) * 100) : 0;
    const parcelHtml = tx.total_installments > 1
      ? `<span class="parcel-tag">${tx.installment_number}/${tx.total_installments}</span>`
      : "";
    const catPill = showCategoryBadge
      ? `<span class="cat-pill" style="background:${cat.color}22; color:${cat.color}">${escapeHtml(cat.label)}</span>`
      : "";
    const txYm = (tx.tx_date || "").slice(0, 7);
    const invDiffHtml =
      !income && isCreditPayment(tx.payment_method) && tx.invoice_ym && tx.invoice_ym !== txYm
        ? `<span class="inv-month-tag">Fat. ${escapeHtml(formatYmShort(tx.invoice_ym))}</span>`
        : "";
    const bankPart = tx.bank_name ? ` • ${escapeHtml(tx.bank_name)}` : "";
    const sign = income ? "+" : "";
    const amtCls = income ? "inspector-tx-amt income-text tnum" : "inspector-tx-amt tnum";
    const barColor = income ? "#34D399" : cat.color;

    return `
      <div class="inspector-tx-row" data-tx-id="${escapeHtml(tx.id)}">
        <div class="inspector-tx-top">
          <div class="inspector-tx-name">
            <span>${escapeHtml(tx.merchant)}</span>
            ${parcelHtml}
            ${catPill}
            ${invDiffHtml}
          </div>
          <span class="${amtCls}">${sign}${formatBRL(tx.amount_cents)}</span>
        </div>
        <div class="cat-progress-bg">
          <div class="cat-progress-fill" style="width:${Math.max(3, pct)}%; background:${barColor}"></div>
        </div>
        <div class="inspector-tx-meta">
          <span>${formatDateBR(tx.tx_date)} • ${escapeHtml(pay.short)}${bankPart}</span>
          <span>${pct}% • clique p/ editar</span>
        </div>
      </div>
    `;
  }

  function renderCategoryInspector(
    catEntries,
    expenses,
    incomes,
    accountCents,
    accountExclInvoiceCents,
    creditCents,
    excludedInvoiceCents,
    creditDestLabel,
    currentMonthObj
  ) {
    const dotEl = document.getElementById("dashDetailDot");
    const titleEl = document.getElementById("dashDetailTitle");
    const subEl = document.getElementById("dashDetailSub");
    const totalEl = document.getElementById("dashDetailTotal");
    const bodyEl = document.getElementById("dashDetailBody");

    const expenseCents = expenses.reduce((a, t) => a + t.amount_cents, 0);
    const incomeCents = incomes.reduce((a, t) => a + t.amount_cents, 0);
    const accountNetCents = incomeCents - accountCents;
    const totalNetCents = incomeCents - (accountExclInvoiceCents + creditCents);
    const shownNetCents = dashScope === "conta" ? accountNetCents : totalNetCents;

    if (dashInspectorMode === "income") {
      dotEl.style.background = "#34D399";
      dotEl.classList.remove("hidden");
      titleEl.textContent = "Ganhos (Receita)";
      subEl.textContent = `${incomes.length} entrada(s) • clique em qualquer item para editar`;
      totalEl.textContent = `+${formatBRL(incomeCents)}`;
      totalEl.className = "inspector-total income-text tnum";

      const sortedInc = [...incomes].sort((a, b) => b.amount_cents - a.amount_cents || b.tx_date.localeCompare(a.tx_date));
      bodyEl.innerHTML = sortedInc.length
        ? sortedInc.map((tx) => buildInspectorItemHtml(tx, incomeCents, false)).join("")
        : `<p class="card-note">Nenhuma receita lançada neste período.</p>`;
    } else if (dashInspectorMode === "balance") {
      dotEl.classList.add("hidden");
      titleEl.textContent = dashScope === "conta" ? "Raio-X do Saldo (À Vista)" : "Raio-X do Saldo (Entradas − Saídas)";
      subEl.textContent = currentMonthObj ? `Composição completa de ${currentMonthObj.full_label}` : "Composição geral do saldo";
      const netPrefix = shownNetCents > 0 ? "+" : shownNetCents < 0 ? "-" : "";
      totalEl.textContent = `${netPrefix}${formatBRL(Math.abs(shownNetCents))}`;
      totalEl.className = `inspector-total tnum ${shownNetCents >= 0 ? "income-text" : "expense-text"}`;

      const eqAccVal = dashScope === "conta" ? accountCents : accountExclInvoiceCents;
      const eqAccLbl = dashScope === "conta" ? "Saídas na Conta" : "Pix / Débito";
      const eqHtml = `
        <div class="balance-xray-equation">
          <div class="xray-box">
            <span>Entradas (Receita)</span>
            <strong class="income-text tnum">+${formatBRL(incomeCents)}</strong>
          </div>
          <div class="xray-box">
            <span>${eqAccLbl}</span>
            <strong class="tnum">-${formatBRL(eqAccVal)}</strong>
          </div>
          <div class="xray-box">
            <span>Cartão de Crédito</span>
            <strong class="accent tnum">-${formatBRL(creditCents)}</strong>
          </div>
        </div>
      `;

      const dueStr = String(state.billing_config.due_day).padStart(2, "0");
      const accPrefix = accountNetCents >= 0 ? "+" : "-";
      const totPrefix = totalNetCents >= 0 ? "+" : "-";
      const excludedNote =
        excludedInvoiceCents > 0
          ? ` O pagamento de fatura anterior (${formatBRL(excludedInvoiceCents)}) foi desconsiderado das saídas do mês para evitar dupla contagem (visível em "À Vista (Conta)").`
          : "";
      const diffNoticeHtml =
        creditCents > 0 || excludedInvoiceCents > 0
          ? `<div class="xray-notice"><strong>Modelo Nubank (Consumo do Mês):</strong> Entradas menos Pix/Débito e Crédito resulta em <strong>${totPrefix}${formatBRL(Math.abs(totalNetCents))}</strong>${creditDestLabel ? ` (Crédito vai p/ Fatura ${escapeHtml(creditDestLabel)}, vence dia ${dueStr})` : ""}. Saldo livre em conta corrente (sem a fatura futura): <strong>${accPrefix}${formatBRL(Math.abs(accountNetCents))}</strong>.${excludedNote}</div>`
          : "";

      const topExpenses = [...expenses].sort((a, b) => b.amount_cents - a.amount_cents).slice(0, 6);
      const topExpHtml = topExpenses.length
        ? `<div class="xray-section-head"><span>MAIORES SAÍDAS (${dashScope === "conta" ? "CONTA" : dashScope === "credito" ? "CRÉDITO" : "GERAL"})</span><span>TOP ${topExpenses.length}</span></div>` +
          topExpenses.map((tx) => buildInspectorItemHtml(tx, expenseCents, true)).join("")
        : `<p class="card-note">Sem gastos registrados neste escopo.</p>`;

      const sortedInc = [...incomes].sort((a, b) => b.amount_cents - a.amount_cents);
      const incHtml = sortedInc.length
        ? `<div class="xray-section-head"><span>ENTRADAS QUE COMPÕEM OS GANHOS</span><span>${sortedInc.length}x</span></div>` +
          sortedInc.map((tx) => buildInspectorItemHtml(tx, incomeCents, false)).join("")
        : "";

      bodyEl.innerHTML = eqHtml + diffNoticeHtml + topExpHtml + incHtml;
    } else {
      // Modo "category"
      if (!dashSelectedCategory || !catEntries.length) {
        dotEl.classList.add("hidden");
        titleEl.textContent = dashScope === "credito" ? "Sem compras no crédito" : "Sem gastos no período";
        subEl.textContent = "Nenhum lançamento encontrado neste escopo";
        totalEl.textContent = formatBRL(0);
        totalEl.className = "inspector-total tnum";
        bodyEl.innerHTML = `<p class="card-note">Troque o escopo acima (Conta / Crédito / Consolidado) ou selecione outro mês.</p>`;
        return;
      }
      const meta = categoryMeta(dashSelectedCategory);
      const catItems = expenses
        .filter((tx) => tx.category === dashSelectedCategory)
        .sort((a, b) => b.amount_cents - a.amount_cents || b.tx_date.localeCompare(a.tx_date));
      const catSum = catItems.reduce((a, t) => a + t.amount_cents, 0);
      const pctOfAll = expenseCents > 0 ? ((catSum / expenseCents) * 100).toFixed(1).replace(".", ",") : "0";

      dotEl.style.background = meta.color;
      dotEl.classList.remove("hidden");
      titleEl.textContent = meta.label;
      subEl.textContent = `${catItems.length} lançamento(s) • ${pctOfAll}% do escopo • clique p/ editar`;
      totalEl.textContent = formatBRL(catSum);
      totalEl.className = "inspector-total tnum";

      bodyEl.innerHTML = catItems.map((tx) => buildInspectorItemHtml(tx, catSum, false)).join("");
    }

    bodyEl.querySelectorAll(".inspector-tx-row").forEach((el) => {
      el.addEventListener("click", () => openEditTxModal(el.dataset.txId));
    });
  }

  function buildTxRowHtml(tx) {
    const cat = categoryMeta(tx.category);
    const pay = paymentMeta(tx.payment_method);
    const income = isIncomeTx(tx);
    const parcelHtml = tx.total_installments > 1
      ? `<span class="parcel-tag">${tx.installment_number}/${tx.total_installments}</span>`
      : "";
    const txYm = (tx.tx_date || "").slice(0, 7);
    const invTag =
      !income && isCreditPayment(tx.payment_method) && tx.invoice_ym && tx.invoice_ym !== txYm
        ? `<span class="inv-month-tag">Fat. ${escapeHtml(formatYmShort(tx.invoice_ym))}</span>`
        : "";
    const bankPart = tx.bank_name ? ` • ${escapeHtml(tx.bank_name)}` : "";
    const amountSign = income ? "+" : "-";
    const amountCls = income ? "tx-amount income-text tnum" : "tx-amount tnum";
    return `
      <div class="tx-row" data-tx-id="${escapeHtml(tx.id)}">
        <div class="tx-left">
          <div class="tx-badge-dot" style="background:${cat.color}22; color:${cat.color}">
            ${income ? "+" : escapeHtml(cat.label.slice(0, 2).toUpperCase())}
          </div>
          <div>
            <div class="tx-merchant">${escapeHtml(tx.merchant)} ${parcelHtml} ${invTag}</div>
            <div class="tx-meta">${escapeHtml(cat.label)} • ${escapeHtml(pay.short)}${bankPart} • ${formatDateBR(tx.tx_date)}</div>
          </div>
        </div>
        <div class="${amountCls}">${amountSign}${formatBRL(tx.amount_cents)}</div>
      </div>
    `;
  }

  // ==================== ANÁLISE & FATURAS ====================
  function computeFilteredMonthlyBars() {
    const viewingOnlyIncome = Boolean(anCategoryFilter && isIncomeCategory(anCategoryFilter));
    const sourceTxs =
      anHorizon === "projection"
        ? [...state.transactions, ...(state.projected_installments || [])]
        : state.transactions;
    const monthsWithCredit = getMonthsWithDetailedCredit();
    const filtered = sourceTxs.filter((tx) => {
      if (tx.status !== "CONFIRMED") return false;
      if (anPaymentFilter && tx.payment_method !== anPaymentFilter) return false;
      if (anCategoryFilter) {
        return tx.category === anCategoryFilter;
      }
      // Por padrão, as barras mensais analisam GASTOS (sem receitas e sem duplicar pgto. de fatura em meses já detalhados no crédito)
      if (isIncomeTx(tx)) return false;
      if (
        anHorizon === "history" &&
        !anPaymentFilter &&
        isInvoicePaymentTx(tx) &&
        monthsWithCredit.has((tx.tx_date || "").slice(0, 7))
      ) {
        return false;
      }
      return true;
    });

    const allConfirmed = state.transactions.filter((tx) => tx.status === "CONFIRMED");
    const baseMonths = anHorizon === "projection" ? state.bars_projection_6m : state.bars_history_6m;
    const effectiveYmForBar = (tx) => {
      if (anHorizon === "projection" && !isIncomeTx(tx) && isCreditPayment(tx.payment_method)) {
        return getCreditInvoiceYm(tx);
      }
      return (tx.tx_date || "").slice(0, 7);
    };
    return baseMonths.map((slot) => {
      const ymPrefix = `${String(slot.year).padStart(4, "0")}-${String(slot.month).padStart(2, "0")}`;
      const items = filtered.filter((tx) => effectiveYmForBar(tx) === ymPrefix);
      const totalCents = items.reduce((a, t) => a + t.amount_cents, 0);
      const monthIncomeCents = allConfirmed
        .filter((tx) => tx.tx_date.startsWith(ymPrefix) && isIncomeTx(tx))
        .reduce((a, t) => a + t.amount_cents, 0);
      const byCat = {};
      const byPay = {};
      items.forEach((tx) => {
        byCat[tx.category] = (byCat[tx.category] || 0) + tx.amount_cents;
        byPay[tx.payment_method] = (byPay[tx.payment_method] || 0) + tx.amount_cents;
      });
      return {
        ...slot,
        total_cents: totalCents,
        count: items.length,
        month_income_cents: monthIncomeCents,
        viewing_only_income: viewingOnlyIncome,
        segments: Object.entries(byCat).sort((a, b) => b[1] - a[1]),
        payments: Object.entries(byPay).sort((a, b) => b[1] - a[1]),
      };
    });
  }

  function renderAnalytics() {
    // Card de Fatura
    const inv = state.invoice;
    document.getElementById("anOpenInvoice").textContent = formatBRL(inv.open_invoice_cents);
    document.getElementById("anOpenInvoiceCount").textContent =
      `${inv.open_month_label || "Ciclo atual"} • ${inv.open_invoice_count} compra(s)`;
    document.getElementById("anCycleProgress").style.width = `${Math.max(5, Math.round(inv.cycle_progress * 100))}%`;
    document.getElementById("anClosingDate").textContent = inv.next_closing_date;
    document.getElementById("anDaysToClose").textContent =
      inv.days_to_close === 0 ? "Fecha hoje" : `em ${inv.days_to_close} dia(s)`;
    document.getElementById("anDueDate").textContent = inv.next_due_date;
    document.getElementById("anDaysToDue").textContent =
      inv.days_to_due === 0 ? "Vence hoje" : `em ${inv.days_to_due} dia(s)`;

    const upStrip = document.getElementById("anUpcomingStrip");
    upStrip.innerHTML = inv.upcoming_invoices
      .map(
        (u) => `
          <div class="upcoming-chip">
            <span>${escapeHtml(u.month_label)}/${String(u.year).slice(-2)} (venc. ${escapeHtml(u.due_date)})</span>
            <strong class="tnum">${formatBRL(u.total_cents)}</strong>
          </div>
        `
      )
      .join("");

    // Chips de filtros
    const payChips = document.getElementById("anPaymentChips");
    payChips.innerHTML =
      `<button class="chip-btn ${anPaymentFilter === null ? "active" : ""}" data-pay="">Todos meios</button>` +
      state.payment_methods
        .map(
          (p) =>
            `<button class="chip-btn ${anPaymentFilter === p.id ? "active" : ""}" data-pay="${escapeHtml(p.id)}">${escapeHtml(p.label)}</button>`
        )
        .join("");
    payChips.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.pay || null;
        anPaymentFilter = anPaymentFilter === val ? null : val;
        renderAnalytics();
      });
    });

    const catChips = document.getElementById("anCategoryChips");
    catChips.innerHTML =
      `<button class="chip-btn ${anCategoryFilter === null ? "active" : ""}" data-cat="">Todas categorias</button>` +
      state.categories
        .map(
          (c) =>
            `<button class="chip-btn ${anCategoryFilter === c.id ? "active" : ""}" data-cat="${escapeHtml(c.id)}">${escapeHtml(c.label)}</button>`
        )
        .join("");
    catChips.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.cat || null;
        anCategoryFilter = anCategoryFilter === val ? null : val;
        renderAnalytics();
      });
    });

    // Barras empilhadas
    const bars = computeFilteredMonthlyBars();
    if (anSelectedMonthIndex >= bars.length) anSelectedMonthIndex = bars.length - 1;
    const active = bars[anSelectedMonthIndex];
    const prev = bars[anSelectedMonthIndex - 1];

    const total6m = bars.reduce((a, b) => a + b.total_cents, 0);
    const nonZero = Math.max(1, bars.filter((b) => b.total_cents > 0).length);
    const viewingIncome = Boolean(active?.viewing_only_income);
    document.getElementById("anConsolidatedLabel").textContent = viewingIncome
      ? "Total de receitas (6m)"
      : anHorizon === "history"
        ? "Consolidado (6m)"
        : "Comprometido (6m)";
    document.getElementById("anConsolidatedVal").textContent = formatBRL(total6m);
    document.getElementById("anAverageVal").textContent = formatBRL(Math.round(total6m / nonZero));
    document.getElementById("anChartTitle").textContent = viewingIncome
      ? anHorizon === "history"
        ? "Receitas por mês (Histórico)"
        : "Projeção de receitas (Próximos 6 meses)"
      : anHorizon === "history"
        ? "Gastos por mês (Histórico)"
        : "Projeção por mês de fatura (Próximos 6 meses)";

    const detailCatHead = document.getElementById("anDetailCatHeading");
    if (detailCatHead) {
      detailCatHead.textContent = viewingIncome ? "ORIGEM DA RECEITA" : "POR TIPO DE GASTO";
    }

    if (active) {
      const hasAnyFilter = Boolean(anPaymentFilter || anCategoryFilter);
      let extraInfo = "";
      if (!hasAnyFilter && !active.viewing_only_income && active.month_income_cents > 0) {
        extraInfo = ` • Ganhos: +${formatBRL(active.month_income_cents)} • Saldo: ${formatBRL(active.month_income_cents - active.total_cents)}`;
      } else if (hasAnyFilter) {
        const parts = [];
        if (anPaymentFilter) parts.push(paymentMeta(anPaymentFilter).label);
        if (anCategoryFilter) parts.push(categoryMeta(anCategoryFilter).label);
        extraInfo = ` • Filtro: ${parts.join(" + ")} (${active.count || 0} item(ns))`;
      }
      document.getElementById("anSelectedMonthFull").textContent = `${active.full_label}${extraInfo}`;
      document.getElementById("anSelectedMonthTotal").textContent =
        active.viewing_only_income ? `+${formatBRL(active.total_cents)}` : formatBRL(active.total_cents);
      if (prev && prev.total_cents > 0) {
        const deltaPct = Math.round(((active.total_cents - prev.total_cents) / prev.total_cents) * 100);
        const sign = deltaPct > 0 ? "+" : "";
        document.getElementById("anSelectedMonthDelta").textContent = `${sign}${deltaPct}% vs ${prev.short_label}`;
      } else {
        document.getElementById("anSelectedMonthDelta").textContent = "";
      }
    }

    const maxMonth = Math.max(1, ...bars.map((b) => b.total_cents));
    const chartEl = document.getElementById("chartMonthlyStacked");
    chartEl.innerHTML = bars
      .map((bar, idx) => {
        const isSel = idx === anSelectedMonthIndex;
        const heightPct = bar.total_cents === 0 ? 4 : Math.max(12, Math.round((bar.total_cents / maxMonth) * 100));
        const segmentsHtml =
          bar.total_cents === 0
            ? `<div style="height:100%; background:#1F2733"></div>`
            : bar.segments
                .map(([catId, cents]) => {
                  const pct = Math.max(4, (cents / bar.total_cents) * 100);
                  return `<div style="height:${pct}%; background:${categoryMeta(catId).color}" title="${escapeHtml(categoryMeta(catId).label)}: ${formatBRL(cents)}"></div>`;
                })
                .join("");
        return `
          <div class="stacked-col ${isSel ? "selected" : ""}" data-idx="${idx}">
            <div class="stacked-bar-wrap">
              <div class="stacked-bar-body" style="height:${heightPct}%">${segmentsHtml}</div>
            </div>
            <span class="stacked-month-pill">${escapeHtml(bar.short_label)}</span>
          </div>
        `;
      })
      .join("");

    chartEl.querySelectorAll(".stacked-col").forEach((el) => {
      el.addEventListener("click", () => {
        anSelectedMonthIndex = Number(el.dataset.idx);
        renderAnalytics();
      });
    });

    // Detalhamento do mês selecionado
    document.getElementById("anDetailHeader").textContent = active
      ? `Detalhamento • ${active.full_label}`
      : "Detalhamento do mês";
    const catDetail = document.getElementById("anDetailCategories");
    const payDetail = document.getElementById("anDetailPayments");

    if (!active || active.total_cents === 0) {
      catDetail.innerHTML = `<p class="card-note">Sem lançamentos neste mês com os filtros atuais.</p>`;
      payDetail.innerHTML = `<p class="card-note">-</p>`;
    } else {
      catDetail.innerHTML = active.segments
        .map(([catId, cents]) => {
          const meta = categoryMeta(catId);
          const pct = Math.round((cents / active.total_cents) * 100);
          return `
            <div class="cat-bar-item">
              <div class="cat-bar-top">
                <div class="cat-dot-name">
                  <span class="cat-dot" style="background:${meta.color}"></span>
                  <span>${escapeHtml(meta.label)}</span>
                  <span class="card-sub">${pct}%</span>
                </div>
                <strong class="tnum">${formatBRL(cents)}</strong>
              </div>
              <div class="cat-progress-bg">
                <div class="cat-progress-fill" style="width:${Math.max(3, pct)}%; background:${meta.color}"></div>
              </div>
            </div>
          `;
        })
        .join("");

      payDetail.innerHTML = active.payments
        .map(([payId, cents]) => {
          const pct = Math.round((cents / active.total_cents) * 100);
          return `
            <div class="pay-row">
              <span>${escapeHtml(paymentMeta(payId).label)} <span class="card-sub">(${pct}%)</span></span>
              <strong class="accent tnum">${formatBRL(cents)}</strong>
            </div>
          `;
        })
        .join("");
    }
  }

  // ==================== EXTRATO ====================
  function renderExtrato() {
    const search = (document.getElementById("txSearchInput").value || "").trim().toLowerCase();
    const typeFilter = document.getElementById("txTypeFilter").value;
    const catFilter = document.getElementById("txCategoryFilter").value;
    const payFilter = document.getElementById("txPaymentFilter").value;
    const todayIso = state.today;

    const allForExtrato = [...state.transactions, ...(state.projected_installments || [])];
    const matched = allForExtrato.filter((tx) => {
      if (typeFilter === "INCOME" && !isIncomeTx(tx)) return false;
      if (typeFilter === "EXPENSE" && isIncomeTx(tx)) return false;
      if (catFilter && tx.category !== catFilter) return false;
      if (payFilter && tx.payment_method !== payFilter) return false;
      if (search) {
        const hay = `${tx.merchant} ${tx.bank_name} ${categoryMeta(tx.category).label}`.toLowerCase();
        if (!hay.includes(search)) return false;
      }
      return true;
    });

    const upcoming = matched
      .filter((t) => t.tx_date > todayIso || t.is_projected)
      .sort((a, b) => a.tx_date.localeCompare(b.tx_date));
    const past = matched.filter((t) => t.tx_date <= todayIso && !t.is_projected);

    const upCard = document.getElementById("txUpcomingCard");
    upCard.classList.toggle("hidden", upcoming.length === 0);
    document.getElementById("txUpcomingCount").textContent = `${upcoming.length} parcela(s) futura(s)`;
    document.getElementById("txUpcomingTable").innerHTML = buildTransactionsTableHtml(upcoming);

    document.getElementById("txPastCount").textContent = `${past.length} lançamento(s)`;
    document.getElementById("txPastTable").innerHTML = buildTransactionsTableHtml(past);

    document.querySelectorAll("[data-edit-tx]").forEach((btn) => {
      btn.addEventListener("click", () => openEditTxModal(btn.dataset.editTx));
    });
  }

  function buildTransactionsTableHtml(list) {
    if (!list.length) {
      return `<p class="card-note">Nenhum lançamento encontrado com os filtros aplicados.</p>`;
    }
    const rows = list
      .map((tx) => {
        const cat = categoryMeta(tx.category);
        const pay = paymentMeta(tx.payment_method);
        const income = isIncomeTx(tx);
        const parcel = tx.total_installments > 1
          ? `<span class="parcel-tag">${tx.installment_number}/${tx.total_installments}</span>`
          : "";
        const projBadge = tx.is_projected ? `<span class="inv-month-tag">Projetada</span>` : "";
        const bankSpan = tx.bank_name ? ` • <span class="card-sub">${escapeHtml(tx.bank_name)}</span>` : "";
        const amtText = income ? `+${formatBRL(tx.amount_cents)}` : `-${formatBRL(tx.amount_cents)}`;
        const amtClass = income ? "tnum text-right income-text" : "tnum text-right";
        const actionCell = tx.is_projected
          ? `<span class="card-sub">Auto</span>`
          : `<button class="btn-outline btn-sm" data-edit-tx="${escapeHtml(tx.id)}">Editar</button>`;
        return `
          <tr>
            <td class="tnum">${formatDateBR(tx.tx_date)}</td>
            <th scope="row"><span>${escapeHtml(tx.merchant)} ${parcel} ${projBadge}</span></th>
            <td>
              <span class="cat-pill" style="background:${cat.color}22; color:${cat.color}">
                ${escapeHtml(cat.label)}
              </span>
            </td>
            <td><span>${escapeHtml(pay.short)}${bankSpan}</span></td>
            <td class="${amtClass}"><strong>${amtText}</strong></td>
            <td class="text-right">${actionCell}</td>
          </tr>
        `;
      })
      .join("");

    return `
      <table class="data-table">
        <caption class="sr-only">Lista de lançamentos financeiros</caption>
        <thead>
          <tr>
            <th scope="col">Data</th>
            <th scope="col">Estabelecimento</th>
            <th scope="col">Categoria</th>
            <th scope="col">Meio / Cartão</th>
            <th scope="col" class="text-right">Valor</th>
            <th scope="col" class="text-right">Ações</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    `;
  }

  // ==================== FIXOS & MEMÓRIA ====================
  function renderIntelligence() {
    const confirmed = state.confirmed_recurrings || [];
    const detected = state.detected_recurrings || [];
    const rules = state.merchant_rules || [];

    const confirmedTotal = confirmed.reduce(
      (a, r) => a + (r.actual_this_month_cents || r.expected_amount_cents),
      0
    );
    const detectedTotal = detected.reduce((a, d) => a + d.last_amount_cents, 0);
    document.getElementById("fixedTotalMonthly").textContent = formatBRL(confirmedTotal);
    const fixedSubEl = document.getElementById("fixedTotalSub");
    if (fixedSubEl) {
      fixedSubEl.textContent =
        detectedTotal > 0
          ? `confirmados / mês • +${formatBRL(detectedTotal)} sugeridos`
          : "confirmados / mês";
    }

    const confEl = document.getElementById("confirmedRecurringsList");
    if (!confirmed.length) {
      confEl.innerHTML = `<p class="card-note">Nenhum gasto fixo confirmado ainda. Confirme uma sugestão abaixo ou marque "Gasto Fixo Mensal" ao lançar.</p>`;
    } else {
      confEl.innerHTML = confirmed
        .map((r) => {
          const statusText = r.paid_this_month
            ? `<span class="status-paid">Pago no mês</span>`
            : `<span class="status-due">Previsto dia ${r.typical_day_of_month}</span>`;
          const delta = r.price_delta_percent
            ? ` • <span class="${r.price_delta_percent > 0 ? "delta-up" : "status-paid"}">${r.price_delta_percent > 0 ? "+" : ""}${r.price_delta_percent}%</span>`
            : "";
          const sourceBadge = r.source === "sheet" ? ` <span class="parcel-tag">Aba Recorrentes</span>` : "";
          const obsNote = r.obs ? ` • ${escapeHtml(r.obs)}` : "";
          const removeBtn =
            r.source === "sheet"
              ? ""
              : `<button class="icon-btn" data-remove-rec="${escapeHtml(r.id)}" title="Remover">✕</button>`;
          return `
            <div class="recurring-row">
              <div>
                <strong>${escapeHtml(r.merchant_name)}</strong>${sourceBadge}
                <div class="tx-meta">${escapeHtml(categoryMeta(r.category).label)} • ${statusText}${delta}${obsNote}</div>
              </div>
              <div class="btn-row">
                <strong class="tnum">${formatBRL(r.actual_this_month_cents || r.expected_amount_cents)}</strong>
                ${removeBtn}
              </div>
            </div>
          `;
        })
        .join("");

      confEl.querySelectorAll("[data-remove-rec]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/recurrings/${encodeURIComponent(btn.dataset.removeRec)}`, { method: "DELETE" });
          showToast("Gasto fixo removido.");
          await refreshState();
        });
      });
    }

    const detEl = document.getElementById("detectedRecurringsList");
    if (!detected.length) {
      detEl.innerHTML = `<p class="card-note">Nenhuma sugestão pendente. Contas que se repetem em 2+ meses com valor consistente aparecem aqui.</p>`;
    } else {
      detEl.innerHTML = detected
        .map((d, idx) => {
          const delta = d.price_delta_percent
            ? ` • <span class="${d.price_delta_percent > 0 ? "delta-up" : "status-paid"}">Reajuste ${d.price_delta_percent > 0 ? "+" : ""}${d.price_delta_percent}%</span>`
            : "";
          return `
            <div class="recurring-row detected">
              <div>
                <strong>${escapeHtml(d.merchant_name)}</strong>
                <div class="tx-meta">${d.months_observed} meses • dia ~${d.typical_day_of_month}${delta}</div>
              </div>
              <div class="btn-row">
                <strong class="tnum">${formatBRL(d.last_amount_cents)}</strong>
                <button class="btn-primary btn-sm" data-confirm-det="${idx}">Confirmar</button>
                <button class="icon-btn" data-dismiss-det="${escapeHtml(d.normalized_key)}" title="Ignorar">✕</button>
              </div>
            </div>
          `;
        })
        .join("");

      detEl.querySelectorAll("[data-confirm-det]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const item = detected[Number(btn.dataset.confirmDet)];
          await apiFetch("/api/recurrings/confirm", {
            method: "POST",
            json: {
              merchant_name: item.merchant_name,
              category: item.category,
              payment_method: item.payment_method,
              expected_amount_cents: item.last_amount_cents,
              typical_day_of_month: item.typical_day_of_month,
            },
          });
          showToast(`"${item.merchant_name}" confirmado como gasto fixo!`);
          await refreshState();
        });
      });

      detEl.querySelectorAll("[data-dismiss-det]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch("/api/recurrings/dismiss", {
            method: "POST",
            json: { normalized_key: btn.dataset.dismissDet },
          });
          showToast("Sugestão ignorada.");
          await refreshState();
        });
      });
    }

    const memQuery = normalizeKey(document.getElementById("memorySearchInput")?.value || "");
    const filteredRules = memQuery
      ? rules.filter(
          (r) =>
            normalizeKey(r.display_name).includes(memQuery) ||
            normalizeKey(categoryMeta(r.category).label).includes(memQuery)
        )
      : rules;
    document.getElementById("memoryCountSub").textContent = memQuery
      ? `${filteredRules.length} de ${rules.length} estabelecimento(s)`
      : `${rules.length} estabelecimento(s) memorizado(s)`;
    const memEl = document.getElementById("memoryRulesList");
    if (!rules.length) {
      memEl.innerHTML = `<p class="card-note">A memória será populada automaticamente conforme você lança gastos ou importa sua planilha.</p>`;
    } else if (!filteredRules.length) {
      memEl.innerHTML = `<p class="card-note">Nenhum estabelecimento encontrado para esse filtro.</p>`;
    } else {
      memEl.innerHTML = filteredRules
        .map((r) => {
          const cat = categoryMeta(r.category);
          return `
            <span class="memory-chip" style="border-color:${cat.color}55">
              <span class="cat-dot" style="background:${cat.color}"></span>
              <span><strong>${escapeHtml(r.display_name)}</strong> → ${escapeHtml(cat.label)} (${r.usage_count}x)</span>
              <button data-del-rule="${escapeHtml(r.normalized_key)}" title="Esquecer">✕</button>
            </span>
          `;
        })
        .join("");

      memEl.querySelectorAll("[data-del-rule]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await apiFetch(`/api/memory/${encodeURIComponent(btn.dataset.delRule)}`, { method: "DELETE" });
          showToast("Regra removida da memória.");
          await refreshState();
        });
      });
    }
  }

  // ==================== MODAL NOVO / EDITAR GASTO / RECEBIMENTO ====================
  function ensureSelectOption(selectEl, value) {
    if (!value) return;
    if (!Array.from(selectEl.options).some((o) => o.value === value)) {
      selectEl.add(new Option(value, value));
    }
    selectEl.value = value;
  }

  function setModalKind(kind, isEdit = false) {
    modalKind = kind === "INCOME" ? "INCOME" : "EXPENSE";
    const isInc = modalKind === "INCOME";

    document.querySelectorAll("#txTypeToggle .type-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.kind === modalKind);
    });

    document.getElementById("txMerchantLabel").textContent = isInc
      ? "Origem / Descrição da Receita *"
      : "Descrição / Estabelecimento *";
    document.getElementById("txDateLabel").textContent = isInc
      ? "Data do Recebimento *"
      : "Data da Compra *";
    document.getElementById("txCategoryField").classList.toggle("hidden", isInc);

    const saveBtn = document.getElementById("btnSaveTx");
    saveBtn.classList.toggle("income-mode", isInc);
    saveBtn.textContent = isEdit
      ? "Salvar Alterações"
      : isInc
        ? "Salvar Receita"
        : "Salvar Gasto";

    if (isInc) {
      document.getElementById("txInstallmentBox").classList.add("hidden");
      document.getElementById("txRecurringRow").classList.add("hidden");
      document.getElementById("txInstallments").value = "1";
      document.getElementById("txMarkRecurring").checked = false;
      if (!isEdit && isCreditPayment(document.getElementById("txPayment").value)) {
        document.getElementById("txPayment").value = getDefaultPaymentId("INCOME");
      }
    } else if (!isEdit) {
      document.getElementById("txRecurringRow").classList.remove("hidden");
      updateInstallmentPreviewUI();
    }
  }

  function openNewTxModal() {
    document.getElementById("txModalTitle").textContent = "Novo Lançamento";
    document.getElementById("txFormId").value = "";
    document.getElementById("txFormGroupId").value = "";
    document.getElementById("txMerchant").value = "";
    document.getElementById("txAmount").value = "";
    document.getElementById("txDate").value = state?.today || new Date().toISOString().slice(0, 10);
    document.getElementById("txBank").value = (state?.cards && state.cards[0]) || "Nubank";
    ensureSelectOption(document.getElementById("txCategory"), getDefaultExpenseCategoryId());
    ensureSelectOption(document.getElementById("txPayment"), getDefaultPaymentId("EXPENSE"));
    document.getElementById("txInstallments").value = "1";
    document.getElementById("txAmountIsPerInstallment").value = "false";
    document.getElementById("txMarkRecurring").checked = false;
    document.getElementById("txMemoryHint").classList.add("hidden");
    document.getElementById("txDeleteActions").classList.add("hidden");
    setModalKind("EXPENSE", false);

    openModalDialog(document.getElementById("txModalBackdrop"));
    document.getElementById("txMerchant").focus();
  }

  function openEditTxModal(txId) {
    const tx = state.transactions.find((t) => t.id === txId);
    if (!tx) return;

    const isInc = isIncomeTx(tx);
    document.getElementById("txModalTitle").textContent = isInc
      ? "Editar Receita"
      : tx.total_installments > 1
        ? `Editar Parcela ${tx.installment_number}/${tx.total_installments}`
        : "Editar Gasto";
    document.getElementById("txFormId").value = tx.id;
    document.getElementById("txFormGroupId").value = tx.installment_group_id || "";
    document.getElementById("txMerchant").value = tx.merchant;
    document.getElementById("txAmount").value = (tx.amount_cents / 100).toFixed(2).replace(".", ",");
    document.getElementById("txDate").value = tx.tx_date.slice(0, 10);
    document.getElementById("txBank").value = tx.bank_name || "";
    if (!isInc) {
      ensureSelectOption(document.getElementById("txCategory"), tx.category);
    }
    ensureSelectOption(document.getElementById("txPayment"), tx.payment_method);
    document.getElementById("txMarkRecurring").checked = false;
    document.getElementById("txMemoryHint").classList.add("hidden");

    setModalKind(isInc ? "INCOME" : "EXPENSE", true);
    document.getElementById("txInstallmentBox").classList.add("hidden");
    document.getElementById("txRecurringRow").classList.toggle("hidden", isInc || tx.total_installments > 1);

    const delWrap = document.getElementById("txDeleteActions");
    delWrap.classList.remove("hidden");
    const delGroupBtn = document.getElementById("btnDeleteGroupTx");
    if (tx.installment_group_id && tx.total_installments > 1) {
      delGroupBtn.textContent = `Excluir todas (${tx.total_installments}x)`;
      delGroupBtn.classList.remove("hidden");
    } else {
      delGroupBtn.classList.add("hidden");
    }

    openModalDialog(document.getElementById("txModalBackdrop"));
  }

  function closeTxModal() {
    closeModalDialog(document.getElementById("txModalBackdrop"));
  }

  function parseClientAmountCents(raw) {
    const cleaned = String(raw || "").replace(/r\$/gi, "").replace(/\s/g, "");
    if (!cleaned) return 0;
    let normalized = cleaned;
    if (cleaned.includes(",") && cleaned.includes(".")) {
      normalized = cleaned.lastIndexOf(",") > cleaned.lastIndexOf(".")
        ? cleaned.replace(/\./g, "").replace(",", ".")
        : cleaned.replace(/,/g, "");
    } else if (cleaned.includes(",")) {
      normalized = cleaned.replace(",", ".");
    }
    const val = Number(normalized);
    return Number.isFinite(val) && val > 0 ? Math.round(val * 100) : 0;
  }

  function updateInstallmentPreviewUI() {
    const isEdit = Boolean(document.getElementById("txFormId").value);
    if (isEdit || modalKind === "INCOME") return;
    const pay = document.getElementById("txPayment").value;
    const isCredit = isCreditPayment(pay);
    const box = document.getElementById("txInstallmentBox");
    box.classList.toggle("hidden", !isCredit);
    if (!isCredit) return;

    const inst = Number(document.getElementById("txInstallments").value || 1);
    const perWrap = document.getElementById("txPerInstallmentWrap");
    const preview = document.getElementById("txInstallmentPreview");
    const recRow = document.getElementById("txRecurringRow");

    perWrap.classList.toggle("hidden", inst <= 1);
    recRow.classList.toggle("hidden", inst > 1);
    if (inst <= 1) {
      preview.classList.add("hidden");
      return;
    }

    const cents = parseClientAmountCents(document.getElementById("txAmount").value);
    const isPer = document.getElementById("txAmountIsPerInstallment").value === "true";
    if (cents > 0) {
      const perParcel = isPer ? cents : Math.floor(cents / inst) + (cents % inst);
      const total = isPer ? cents * inst : cents;
      preview.textContent = `${inst}x de ${formatBRL(perParcel)} • Total ${formatBRL(total)} (lançadas mês a mês na fatura)`;
      preview.classList.remove("hidden");
    } else {
      preview.classList.add("hidden");
    }
  }

  // Auto-sugestão em tempo real pela Memória de Estabelecimentos
  let memoryDebounce = null;
  function handleMerchantTyping() {
    if (document.getElementById("txFormId").value) return;
    clearTimeout(memoryDebounce);
    const val = document.getElementById("txMerchant").value.trim();
    const hint = document.getElementById("txMemoryHint");
    if (val.length < 3) {
      hint.classList.add("hidden");
      return;
    }
    memoryDebounce = setTimeout(async () => {
      try {
        const res = await apiFetch("/api/memory/suggest", { method: "POST", json: { merchant: val } });
        if (res.match) {
          if (isIncomeCategory(res.match.category)) {
            setModalKind("INCOME", false);
          } else {
            setModalKind("EXPENSE", false);
            ensureSelectOption(document.getElementById("txCategory"), res.match.category);
          }
          ensureSelectOption(document.getElementById("txPayment"), res.match.preferred_payment_method);
          updateInstallmentPreviewUI();
          hint.textContent = `Memória reconhecida: ${res.match.display_name} → ${categoryMeta(res.match.category).label} (${paymentMeta(res.match.preferred_payment_method).short})`;
          hint.classList.remove("hidden");
        } else {
          hint.classList.add("hidden");
        }
      } catch (_) {
        // silencioso
      }
    }, 220);
  }

  // ==================== IMPORTAÇÃO EXCEL ====================
  async function uploadExcelFile(file) {
    if (!file) return;
    const box = document.getElementById("importResultBox");
    box.className = "import-result";
    box.textContent = `Processando "${file.name}" localmente...`;
    box.classList.remove("hidden");

    const formData = new FormData();
    formData.append("file", file);

    try {
      const res = await apiFetch("/api/import", { method: "POST", body: formData });
      const destLabel = state?.storage_status?.mode === "excel" ? "na planilha Excel" : "no SQLite local";
      const lines = [
        `Importação concluída (${res.detected_format})`,
        `• ${res.added_count} lançamento(s) importado(s) ${destLabel}`,
      ];
      if (res.duplicate_count > 0) lines.push(`• ${res.duplicate_count} duplicado(s) ignorado(s)`);
      if (res.skipped_rows > 0) lines.push(`• ${res.skipped_rows} linha(s) inválida(s) ignorada(s)`);
      lines.push(`• Memória atualizada (${res.learned_rules_count} estabelecimentos)`);
      box.textContent = lines.join("\n");
      showToast(`${res.added_count} lançamento(s) importado(s)!`);
      await refreshState();
    } catch (err) {
      box.className = "import-result error";
      box.textContent = err.message;
    }
  }

  // ==================== EVENT LISTENERS ====================
  function bindEvents() {
    // Navegação sidebar
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    document.getElementById("btnDashSeeAll").addEventListener("click", () => switchView("transactions"));
    document.getElementById("kpiInvoiceJump").addEventListener("click", () => switchView("analytics"));
    document.getElementById("btnEmptyImport").addEventListener("click", () => switchView("import"));
    document.getElementById("btnExtratoImport").addEventListener("click", () => switchView("import"));
    document.getElementById("btnAlertConfig").addEventListener("click", () => switchView("import"));

    const setDashScope = (scope, scrollToExplorer = false) => {
      dashScope = scope;
      dashSelectedCategory = null;
      if (dashInspectorMode === "income" && scope === "credito") {
        dashInspectorMode = "category";
      }
      renderDashboard();
      if (scrollToExplorer) {
        document.getElementById("dashExplorerCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    };

    const jumpToExplorer = (mode) => {
      dashInspectorMode = mode;
      renderDashboard();
      document.getElementById("dashExplorerCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    document.getElementById("kpiIncomeJump").addEventListener("click", () => jumpToExplorer("income"));
    document.getElementById("kpiAccountJump").addEventListener("click", () => setDashScope("all", true));
    document.getElementById("kpiCreditJump").addEventListener("click", () => setDashScope("credito", true));
    document.getElementById("kpiBalanceJump").addEventListener("click", () => jumpToExplorer("balance"));
    document.getElementById("splitBtnConta").addEventListener("click", () => setDashScope("conta", false));
    document.getElementById("splitBtnCredito").addEventListener("click", () => setDashScope("credito", false));

    document.querySelectorAll("#dashScopeControl .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => setDashScope(btn.dataset.scope, false));
    });

    document.getElementById("btnShutdownApp")?.addEventListener("click", async () => {
      if (!window.confirm("Deseja encerrar o servidor local do Controle Financeiro?")) return;
      try {
        await apiFetch("/api/shutdown", { method: "POST" });
      } catch (_) {
        // servidor pode encerrar antes de responder
      }
      document.body.innerHTML = `
        <div style="min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font-family:inherit;padding:24px;">
          <div style="max-width:440px;text-align:center;background:var(--surface);border:1px solid var(--border);border-radius:18px;padding:32px;box-shadow:var(--shadow-dialog);">
            <h2 style="margin-bottom:10px;color:var(--accent);">Controle Financeiro encerrado</h2>
            <p style="color:var(--text-sec);font-size:14px;line-height:1.5;">O servidor local foi finalizado com segurança. Você já pode fechar esta aba do navegador.</p>
          </div>
        </div>
      `;
    });

    document.querySelectorAll("#dashInspectorModeControl .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        dashInspectorMode = btn.dataset.mode;
        renderDashboard();
      });
    });

    document.querySelectorAll("#dashTxTypeControl .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        dashTxType = btn.dataset.txtype;
        document.querySelectorAll("#dashTxTypeControl .seg-btn").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        renderDashboard();
      });
    });

    document.getElementById("dashTxSortSelect").addEventListener("change", (e) => {
      dashTxSort = e.target.value;
      renderDashboard();
    });

    const reloadHandler = async () => {
      closeMobileDrawerFn();
      await refreshState();
      showToast("Planilha recarregada!");
    };
    document.getElementById("btnReloadExcel").addEventListener("click", reloadHandler);
    document.getElementById("btnMobileReloadExcel")?.addEventListener("click", reloadHandler);
    document.getElementById("btnTestAndReload").addEventListener("click", reloadHandler);
    document.getElementById("btnAlertRetry").addEventListener("click", reloadHandler);

    // Seletor de Mês do Dashboard
    document.getElementById("dashMonthSelect").addEventListener("change", (e) => {
      dashSelectedMonth = e.target.value;
      dashSelectedCategory = null;
      updateDashMonthNavButtons();
      renderDashboard();
    });
    document.getElementById("btnDashPrevMonth").addEventListener("click", () => {
      const months = getDashboardMonthsList();
      const idx = months.findIndex((m) => m.ym === dashSelectedMonth);
      if (idx > 0) {
        dashSelectedMonth = months[idx - 1].ym;
        dashSelectedCategory = null;
        document.getElementById("dashMonthSelect").value = dashSelectedMonth;
        updateDashMonthNavButtons();
        renderDashboard();
      }
    });
    document.getElementById("btnDashNextMonth").addEventListener("click", () => {
      const months = getDashboardMonthsList();
      const idx = months.findIndex((m) => m.ym === dashSelectedMonth);
      if (idx !== -1 && idx < months.length - 1) {
        dashSelectedMonth = months[idx + 1].ym;
        dashSelectedCategory = null;
        document.getElementById("dashMonthSelect").value = dashSelectedMonth;
        updateDashMonthNavButtons();
        renderDashboard();
      }
    });

    document.getElementById("storageSettingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch("/api/storage-settings", {
          method: "PUT",
          json: {
            storage_mode: document.getElementById("storageModeSelect").value,
            excel_path: document.getElementById("storageExcelPathInput").value.trim(),
            excel_sheet_name: document.getElementById("storageSheetInput").value.trim() || "Lançamentos",
          },
        });
        dashSelectedMonth = null;
        await refreshState();
        if (res.status?.connected) {
          showToast("Fonte de dados conectada com sucesso!");
        } else {
          showToast(res.status?.error || "Configuração salva, verifique o caminho da planilha.");
        }
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("btnCreateTemplateExcel").addEventListener("click", async () => {
      try {
        await apiFetch("/api/storage/create-template", { method: "POST" });
        showToast("Planilha criada com a aba Lançamentos!");
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Horizonte Análise
    document.querySelectorAll("#analyticsHorizonControl .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        anHorizon = btn.dataset.horizon;
        anSelectedMonthIndex = anHorizon === "history" ? 5 : 0;
        document.querySelectorAll("#analyticsHorizonControl .seg-btn").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        renderAnalytics();
      });
    });

    // Filtros Extrato e Memória
    document.getElementById("txSearchInput").addEventListener("input", renderExtrato);
    document.getElementById("txTypeFilter").addEventListener("change", renderExtrato);
    document.getElementById("txCategoryFilter").addEventListener("change", renderExtrato);
    document.getElementById("txPaymentFilter").addEventListener("change", renderExtrato);
    document.getElementById("memorySearchInput")?.addEventListener("input", renderIntelligence);

    // Toggle Gasto vs Recebimento no modal
    document.querySelectorAll("#txTypeToggle .type-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const isEdit = Boolean(document.getElementById("txFormId").value);
        setModalKind(btn.dataset.kind, isEdit);
      });
    });

    // Modais Novo Gasto
    document.getElementById("btnOpenNewModal").addEventListener("click", openNewTxModal);
    document.getElementById("btnMobileNewModal")?.addEventListener("click", openNewTxModal);
    document.getElementById("btnEmptyNew").addEventListener("click", openNewTxModal);
    document.getElementById("btnExtratoNew").addEventListener("click", openNewTxModal);
    document.getElementById("btnCloseTxModal").addEventListener("click", closeTxModal);
    document.getElementById("btnCancelTxModal").addEventListener("click", closeTxModal);

    document.getElementById("txMerchant").addEventListener("input", handleMerchantTyping);
    document.getElementById("txPayment").addEventListener("change", updateInstallmentPreviewUI);
    document.getElementById("txInstallments").addEventListener("change", updateInstallmentPreviewUI);
    document.getElementById("txAmount").addEventListener("input", updateInstallmentPreviewUI);
    document.getElementById("txAmountIsPerInstallment").addEventListener("change", updateInstallmentPreviewUI);

    document.getElementById("txForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const txId = document.getElementById("txFormId").value;
      const isInc = modalKind === "INCOME";
      const payload = {
        merchant: document.getElementById("txMerchant").value.trim(),
        amount: document.getElementById("txAmount").value.trim(),
        tx_date: document.getElementById("txDate").value,
        bank_name: document.getElementById("txBank").value.trim(),
        category: isInc ? getIncomeCategoryId() : document.getElementById("txCategory").value,
        payment_method: document.getElementById("txPayment").value,
        total_installments: isInc ? 1 : Number(document.getElementById("txInstallments").value || 1),
        amount_is_per_installment: isInc ? false : document.getElementById("txAmountIsPerInstallment").value === "true",
        mark_as_recurring: isInc ? false : document.getElementById("txMarkRecurring").checked,
      };
      try {
        if (txId) {
          await apiFetch(`/api/transactions/${encodeURIComponent(txId)}`, { method: "PUT", json: payload });
          showToast(isInc ? "Receita atualizada!" : "Lançamento atualizado!");
        } else {
          const res = await apiFetch("/api/transactions", { method: "POST", json: payload });
          showToast(
            isInc
              ? "Receita salva como saldo positivo!"
              : res.created_count > 1
                ? `Compra salva em ${res.created_count}x!`
                : "Gasto salvo!"
          );
        }
        closeTxModal();
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("btnDeleteSingleTx").addEventListener("click", async () => {
      const txId = document.getElementById("txFormId").value;
      if (!txId) return;
      try {
        await apiFetch(`/api/transactions/${encodeURIComponent(txId)}`, { method: "DELETE" });
        closeTxModal();
        showToast("Lançamento excluído.");
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("btnDeleteGroupTx").addEventListener("click", async () => {
      const groupId = document.getElementById("txFormGroupId").value;
      if (!groupId) return;
      try {
        const res = await apiFetch(`/api/installment-groups/${encodeURIComponent(groupId)}`, { method: "DELETE" });
        closeTxModal();
        showToast(`${res.deleted_count} parcela(s) excluída(s).`);
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    // ==================== MODAL METAS DE ORÇAMENTO ====================
    const updateBudgetsTotalDisplay = () => {
      let sum = 0;
      document.querySelectorAll("#budgetsListContainer input[data-budget-cat]").forEach((inp) => {
        sum += parseClientAmountCents(inp.value);
      });
      document.getElementById("budgetsTotalDisplay").textContent = formatBRL(sum);
    };

    const openBudgetsModal = () => {
      const container = document.getElementById("budgetsListContainer");
      const budgets = state?.category_budgets || {};
      const expenseCats = (state?.categories || []).filter((c) => c.kind !== "INCOME");
      container.innerHTML = expenseCats
        .map((cat) => {
          const curCents = Number(budgets[cat.id] || 0);
          const curVal = curCents > 0 ? (curCents / 100).toFixed(2).replace(".", ",") : "";
          return `
            <label class="budget-edit-row">
              <span class="budget-edit-name">
                <span class="cat-dot" style="background:${cat.color}"></span>
                <span>${escapeHtml(cat.label)}</span>
              </span>
              <input type="text" class="input-field tnum" data-budget-cat="${escapeHtml(cat.id)}" value="${escapeHtml(curVal)}" placeholder="Sem meta" inputmode="decimal" />
            </label>
          `;
        })
        .join("");

      container.querySelectorAll("input[data-budget-cat]").forEach((inp) => {
        inp.addEventListener("input", updateBudgetsTotalDisplay);
      });
      updateBudgetsTotalDisplay();
      openModalDialog(document.getElementById("budgetsModalBackdrop"));
    };

    const closeBudgetsModal = () => closeModalDialog(document.getElementById("budgetsModalBackdrop"));
    document.getElementById("btnOpenBudgetsModal")?.addEventListener("click", openBudgetsModal);
    document.getElementById("btnCloseBudgetsModal")?.addEventListener("click", closeBudgetsModal);
    document.getElementById("btnCancelBudgetsModal")?.addEventListener("click", closeBudgetsModal);
    document.getElementById("budgetsForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const map = {};
      document.querySelectorAll("#budgetsListContainer input[data-budget-cat]").forEach((inp) => {
        map[inp.dataset.budgetCat] = parseClientAmountCents(inp.value);
      });
      try {
        await apiFetch("/api/category-budgets", { method: "PUT", json: { budgets: map } });
        closeBudgetsModal();
        showToast("Metas de orçamento salvas!");
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Privacidade, Temas e Expandir Lançamentos
    document.getElementById("btnPrivacyToggle")?.addEventListener("click", togglePrivacyMode);
    document.getElementById("btnMobilePrivacyToggle")?.addEventListener("click", togglePrivacyMode);
    document.querySelectorAll("[data-theme-pick]").forEach((btn) => {
      btn.addEventListener("click", () => applyTheme(btn.dataset.themePick, true));
    });
    document.getElementById("btnDashExpandAll")?.addEventListener("click", () => {
      dashShowAllRecent = !dashShowAllRecent;
      renderDashboard();
    });

    // Modal Fatura
    const closeBilling = () => closeModalDialog(document.getElementById("billingModalBackdrop"));
    document.getElementById("btnEditBillingCycle").addEventListener("click", () => {
      document.getElementById("billingClosingDay").value = state.billing_config.closing_day;
      document.getElementById("billingDueDay").value = state.billing_config.due_day;
      openModalDialog(document.getElementById("billingModalBackdrop"));
    });
    document.getElementById("btnCloseBillingModal").addEventListener("click", closeBilling);
    document.getElementById("btnCancelBillingModal").addEventListener("click", closeBilling);
    document.getElementById("billingForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiFetch("/api/billing-config", {
          method: "PUT",
          json: {
            closing_day: Number(document.getElementById("billingClosingDay").value),
            due_day: Number(document.getElementById("billingDueDay").value),
          },
        });
        closeBilling();
        showToast("Datas da fatura atualizadas!");
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Drag & Drop Excel
    const dropzone = document.getElementById("excelDropzone");
    const fileInput = document.getElementById("excelFileInput");
    document.getElementById("btnChooseExcel").addEventListener("click", (e) => {
      e.stopPropagation();
      fileInput.click();
    });
    dropzone.addEventListener("click", () => fileInput.click());
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      if (e.dataTransfer.files?.length) uploadExcelFile(e.dataTransfer.files[0]);
    });
    fileInput.addEventListener("change", () => {
      if (fileInput.files?.length) {
        uploadExcelFile(fileInput.files[0]);
        fileInput.value = "";
      }
    });

    // Demo & Clear
    const handleSeed = async () => {
      try {
        const res = await apiFetch("/api/demo/seed", { method: "POST" });
        dashSelectedMonth = null;
        showToast(`${res.added_count} lançamentos de exemplo carregados!`);
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    };
    document.getElementById("btnEmptyDemo").addEventListener("click", handleSeed);
    document.getElementById("btnSeedDemo").addEventListener("click", handleSeed);

    document.getElementById("btnClearDatabase").addEventListener("click", async () => {
      if (!window.confirm("Tem certeza que deseja limpar todos os lançamentos e regras do banco local?")) return;
      try {
        await apiFetch("/api/demo/clear", { method: "POST" });
        dashSelectedMonth = null;
        showToast("Banco local limpo.");
        await refreshState();
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  initPreferences();
  setupModalDialogs();
  setupMobileDrawer();
  bindEvents();
  refreshState().catch((err) => showToast(err.message));
})();
