// Applicazione frontend principale FleetBook
const TAB_PATHS = {
  dashboard: "/",
  fleet: "/flotta",
  trips: "/viaggi",
  refuels: "/rifornimenti",
  photos: "/foto",
  accounting: "/contabilita",
  reports: "/report",
  issues: "/manutenzione",
  admin: "/utenti",
  profile: "/profilo",
};

const PATH_TABS = {
  "/": "dashboard",
  "/dashboard": "dashboard",
  "/flotta": "fleet",
  "/viaggi": "trips",
  "/rifornimenti": "refuels",
  "/foto": "photos",
  "/contabilita": "accounting",
  "/report": "reports",
  "/manutenzione": "issues",
  "/utenti": "admin",
  "/profilo": "profile",
};

const TAB_TITLES = {
  dashboard: "Dashboard",
  fleet: "Flotta Veicoli",
  trips: "Registro Viaggi",
  refuels: "Rifornimenti & Cicli",
  photos: "Revisione Foto",
  accounting: "Contabilità & Saldi",
  reports: "Report & PDF",
  issues: "Manutenzione",
  admin: "Amministrazione & Utenti",
  profile: "Area Personale",
};

function resolveInitialTab(initialTab, isAdmin) {
  let cleanPath = "/";
  try {
    cleanPath = (window.location.pathname || "/").replace(/\/+$/, "") || "/";
  } catch (_) {}
  const fromPath = PATH_TABS[cleanPath];
  const candidate = fromPath || initialTab || "dashboard";
  if (candidate === "admin" && !isAdmin) return "dashboard";
  return candidate;
}

window.scuApp = function(initialUser, initialTab = "dashboard") {
  let initialBudgetId = initialUser.default_budget_id ? String(initialUser.default_budget_id) : "";
  try {
    localStorage.removeItem("fleetbook_active_budget_id");
    const sessVal = sessionStorage.getItem(`fleetbook_session_budget_id_${initialUser.id}`);
    if (sessVal !== null) {
      initialBudgetId = sessVal === "__ALL__" ? "" : sessVal;
    }
  } catch (_) {}

  const startTab = resolveInitialTab(initialTab, initialUser.role === "admin");

  return {
    user: initialUser,
    isAdmin: initialUser.role === "admin",
    tab: startTab,
    theme: localStorage.getItem("scu_theme") || "auto",
    displayCurrency: localStorage.getItem("fleetbook_display_currency") || "EUR",
    inputCurrency: localStorage.getItem("fleetbook_input_currency") || "EUR",
    zarPerEur: 20.0,
    online: navigator.onLine,
    loading: false,
    _loadSeq: 0,
    initialLoading: true,
    nowTick: Date.now(),
    busyActionKey: null,
    installPrompt: null,
    toasts: [],

    // Dati principali
    dashboard: { vehicles: [], active_trips: [], personal_summary: { recent_trips: [], recent_entries: [] }, alerts: [], global_summary: null },
    activeUsers: [],
    allUsers: [],
    trips: [],
    anomalies: [],
    refuels: [],
    cycles: [],
    groupSummary: { users: [] },
    personalOverview: null,
    budgets: [],
    activeBudgetId: initialBudgetId,
    showInactiveBudgets: false,
    budgetGroupFilter: "",
    fleetVehicles: [],
    allVehicles: [],
    allVehiclesHistory: [],
    convoys: [],
    convoyLinkMode: false,
    selectedConvoySegmentIds: [],
    showArchivedVehicles: false,
    showAllFleetVehicles: false,
    ledger: [],
    settlements: [],
    issues: [],
    mediaItems: [],
    mediaCounts: { total: 0, pending: 0, verified: 0, flagged: 0 },
    mediaFilters: { review_status: "", entity_type: "", vehicle_id: "", include_chain: true, uploaded_by_id: "" },
    auditLogs: [],
    dbDiagnostics: null,
    dbRepairResult: null,
    dbRepairBusy: false,
    settingsData: { org_name: "", project_name: "", forgotten_trip_hours: 12, zar_per_eur: "20", work_costs_charged_to_users: true },
    outbox: [],
    notifications: [],
    unreadNotificationsCount: 0,
    pushState: { supported: false, permission: "default", subscribed: false, subscribedCount: 0, busy: false, isIosNeedsInstall: false },
    reportPreview: { kind: "trips", rows: [], count: 0, statement: null },
    reportFilters: { kind: "trips", vehicle_id: "", include_chain: true, driver_id: "", user_id: "", budget_id: initialBudgetId, trip_type: "", destination: "", date_from: "", date_to: "" },
    tripFilters: { vehicle_id: "", include_chain: true, status: "", trip_type: "", driver_id: "", date_from: "", date_to: "", search: "" },
    refuelFilters: { vehicle_id: "", include_chain: true },
    issueFilters: { vehicle_id: "", status: "" },
    ledgerFilters: { user_id: "", entry_type: "", search: "" },
    selectedVehicleDetail: null,
    chartInstance: null,

    // Modali e Form
    modal: null, // 'startTrip' | 'stopTrip' | 'endTrip' | 'cancelTrip' | 'forceCloseTrip' | 'refuel' | 'rectifyRefuel' | 'issue' | 'settlement' | 'user' | 'vehicle' | 'reconstruct' | 'photo' | 'vehicleDoc' | 'adjustment'
    mobileMenuOpen: false,
    quickActionsOpen: false,
    confirmDialog: null,
    photoPreviewUrl: null,
    photoModalError: "",
    photoBlobCache: {},
    photoFailedIds: {},
    submitting: false,
    stopTripTarget: null,
    endTripTarget: null,
    photoFocusNotes: false,
    _lastFocusedEl: null,

    startForm: { vehicle_id: "", vehicle_label: "", allowVehiclePick: false, driver_id: "", start_odometer: 0, trip_type: "WORK", origin: "Sede", destination: "", passenger_ids: [], budget_id: "", notes: "", photo: null, convoy_mode: "none", convoy_id: "", convoy_name: "" },
    stopForm: { trip_id: null, current_odometer: 0, next_destination: "", next_trip_type: "WORK", next_driver_id: "", next_passenger_ids: [], budget_id: "", notes: "", photo: null, keep_convoy: false, current_convoy_id: null, current_convoy_name: "" },
    convoyStartForm: { name: "", trip_type: "PERSONAL", origin: "Sede", destination: "", notes: "", cars: [] },
    convoyLinkForm: { segment_ids: [], convoy_id: "", name: "", notes: "" },
    replaceForm: {
      old_vehicle_id: null,
      old_vehicle_name: "",
      old_vehicle_plate: "",
      old_current_odometer: 0,
      old_rental_start_date: "",
      old_rental_daily_km_limit: null,
      old_rental_start_odometer: null,
      old_rental_rollover_km: 0,
      old_has_open_fuel_cycle: false,
      old_open_cycle_km: null,
      swap_date: "",
      old_final_odometer: 0,
      archive_old_vehicle: true,
      mode: "create",
      new_name: "",
      new_make: "",
      new_model: "",
      new_plate: "",
      new_start_odometer: 0,
      new_daily_km_limit: "",
      new_insurance_expiry: "",
      new_inspection_expiry: "",
      new_budget_id: "",
      new_notes: "",
      target_vehicle_id: "",
      rollover_km_override: "",
      notes: "",
    },
    endForm: { trip_id: null, end_odometer: 0, notes: "", report_issue: false, issue_category: "OTHER", issue_priority: "MEDIUM", issue_description: "", photo: null },
    retroForm: { vehicle_id: "", driver_id: "", _prev_driver_id: "", started_at: "", ended_at: "", notes: "", start_photo: null, end_photo: null, segments: [] },
    editTripForm: { id: null, vehicle_id: "", vehicle_label: "", driver_id: "", _prev_driver_id: "", started_at: "", ended_at: "", notes: "", start_photo: null, end_photo: null, clear_start_photo: false, clear_end_photo: false, has_start_photo: false, has_end_photo: false, segments: [] },
    cancelForm: { trip_id: null, reason: "" },
    forceCloseForm: { trip_id: null, end_odometer: 0, reason: "" },
    refuelForm: { vehicle_id: "", payer_id: initialUser.id, odometer: 0, refuel_date: "", amount: "", currency: "EUR", exchange_rate_zar_per_eur: "20", liters: "", refuel_type: "FULL", budget_id: "", notes: "", photo: null },
    budgetForm: { id: null, name: "", category: "WORK_FUEL", group_name: "", allocated_amount: "", currency: "EUR", exchange_rate_zar_per_eur: "20", vehicle_id: "", vehicle_ids: [], period_start: "", period_end: "", alert_threshold_pct: 80, auto_track_work_costs: false, auto_track_members_personal: false, member_ids: [], notes: "" },
    budgetTxForm: { budget_id: null, budget_name: "", tx_type: "EXPENSE", amount: "", currency: "EUR", exchange_rate_zar_per_eur: "20", description: "", vehicle_id: "" },
    rectifyForm: { refuel_id: null, void_only: false, reason: "", new_odometer: "", new_amount: "", new_currency: "EUR", new_exchange_rate_zar_per_eur: "20", new_liters: "", new_refuel_type: "FULL" },
    issueForm: { vehicle_id: "", category: "MECHANICAL", priority: "MEDIUM", description: "", photo: null },
    issueEditForm: { id: null, status: "OPEN", priority: "MEDIUM", admin_notes: "" },
    settlementForm: { from_user_id: initialUser.id, to_user_id: "", amount: "", currency: "EUR", exchange_rate_zar_per_eur: "20", payment_method: "Bonifico / Contanti", budget_id: "", notes: "" },
    cancelSettlementForm: { settlement_id: null, label: "", reason: "" },
    adjustmentForm: { kind: "reimbursement", user_id: "", amount: "", currency: "EUR", exchange_rate_zar_per_eur: "20", budget_id: "", description: "" },
    userForm: { id: null, full_name: "", email: "", role: "volunteer", budget_ids: [] },
    vehicleForm: { id: null, name: "", make: "", model: "", plate: "", current_odometer: 0, status: "AVAILABLE", insurance_expiry: "", inspection_expiry: "", rental_start_date: "", rental_end_date: "", rental_daily_km_limit: "", rental_start_odometer: "", replaces_vehicle_id: "", rental_rollover_km_override: "", budget_id: "", notes: "" },
    vehicleDocForm: { vehicle_id: null, title: "", doc_type: "ASSICURAZIONE", expiry_date: "", notes: "", file: null },
    reconstructForm: { anomaly_id: null, driver_id: "", trip_type: "WORK", destination: "", passenger_ids: [], resolution_notes: "", dismiss: false },
    photoModalUrl: "",
    photoModalMeta: null,
    photoReviewNotes: "",

    async init() {
      try {
        window.history.replaceState({ tab: this.tab }, "", this.pathForTab(this.tab));
      } catch (_) {}
      this.updateDocumentTitle(this.tab);

      window.addEventListener("popstate", (e) => {
        if (this.confirmDialog) this.resolveConfirm(false);
        this.modal = null;
        this.photoFocusNotes = false;
        this.mobileMenuOpen = false;
        this.quickActionsOpen = false;
        const targetTab = (e.state && e.state.tab) ? e.state.tab : this.tabFromPath(window.location.pathname);
        this.switchTab(targetTab, { pushHistory: false });
      });

      window.addEventListener("online", async () => {
        this.online = true;
        this.toast("Connessione ripristinata", "success");
        await this.syncNow();
      });
      window.addEventListener("offline", () => {
        this.online = false;
        this.toast("Modalità offline attiva: i dati in coda verranno salvati sul dispositivo", "warning");
      });
      window.addEventListener("beforeinstallprompt", (e) => {
        e.preventDefault();
        this.installPrompt = e;
      });
      if (window.matchMedia) {
        try {
          window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
            this.syncThemeColorMeta();
            if (this.theme === "auto") {
              this.$nextTick(() => this.renderCharts());
            }
          });
        } catch (_) {}
      }
      this.syncThemeColorMeta();
      this.$watch("modal", () => this.syncOverlayState());
      this.$watch("quickActionsOpen", () => this.syncOverlayState());
      this.$watch("mobileMenuOpen", () => this.syncOverlayState());
      this.$watch("confirmDialog", () => this.syncOverlayState());
      setInterval(() => {
        this.nowTick = Date.now();
      }, 30000);

      await this.refreshOutbox();
      await this.loadAll();
      if (this.tab === "reports") {
        await this.loadReportPreview();
      }
      if (this.online) {
        await this.syncNow(true);
      }
    },

    icon(name, size = 18) {
      return window.SCUIcons.svg(name, size);
    },

    syncThemeColorMeta() {
      try {
        const isDark =
          this.theme === "dark" ||
          (this.theme === "auto" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
        const meta = document.getElementById("meta-theme-color");
        if (meta) meta.setAttribute("content", isDark ? "#07090F" : "#EEF2F8");
      } catch (_) {}
    },

    setTheme(val) {
      this.theme = val;
      localStorage.setItem("scu_theme", val);
      document.documentElement.setAttribute("data-theme", val);
      this.syncThemeColorMeta();
      this.$nextTick(() => this.renderCharts());
    },

    openConfirm({ title, message, confirmLabel = "Elimina", cancelLabel = "Annulla", tone = "danger" }) {
      if (this.confirmDialog && typeof this.confirmDialog.resolve === "function") {
        this.confirmDialog.resolve(false);
      }
      return new Promise((resolve) => {
        this.confirmDialog = { title, message, confirmLabel, cancelLabel, tone, resolve };
      });
    },

    resolveConfirm(result) {
      const dlg = this.confirmDialog;
      this.confirmDialog = null;
      if (dlg && typeof dlg.resolve === "function") {
        dlg.resolve(Boolean(result));
      }
    },

    hasOpenOverlay() {
      return Boolean(
        this.confirmDialog !== null ||
        this.modal !== null ||
        this.quickActionsOpen ||
        this.mobileMenuOpen
      );
    },

    activeOverlayEl() {
      if (this.confirmDialog !== null) return document.querySelector(".ios-confirm-dialog");
      if (this.modal !== null) return document.querySelector(".modal-panel");
      if (this.quickActionsOpen) return document.querySelector(".quick-action-sheet");
      if (this.mobileMenuOpen) return document.querySelector(".mobile-more-sheet");
      return null;
    },

    overlayFocusableElements(root) {
      if (!root) return [];
      const selector = [
        "a[href]",
        "button:not([disabled])",
        'input:not([disabled]):not([type="hidden"])',
        "select:not([disabled])",
        "textarea:not([disabled])",
        "summary",
        '[tabindex]:not([tabindex="-1"])',
      ].join(", ");
      return Array.from(root.querySelectorAll(selector)).filter(
        (el) => el.offsetParent !== null && !el.hasAttribute("inert")
      );
    },

    focusActiveOverlay() {
      const container = this.activeOverlayEl();
      if (!container) return;
      if (container.contains(document.activeElement)) return;
      const focusables = this.overlayFocusableElements(container);
      const preferred = focusables.find((el) => {
        const tag = el.tagName;
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return true;
        return false;
      });
      const fallback = focusables[0] || container;
      const target = preferred || fallback;
      if (target && typeof target.focus === "function") {
        try {
          target.focus({ preventScroll: true });
        } catch (_) {
          target.focus();
        }
      }
    },

    syncOverlayState() {
      if (this.hasOpenOverlay()) {
        if (!document.body.classList.contains("modal-open")) {
          this._lastFocusedEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
          document.body.classList.add("modal-open");
        }
        this.$nextTick(() => this.focusActiveOverlay());
      } else {
        document.body.classList.remove("modal-open");
        const prev = this._lastFocusedEl;
        this._lastFocusedEl = null;
        if (prev && prev.isConnected && typeof prev.focus === "function") {
          this.$nextTick(() => {
            try {
              prev.focus({ preventScroll: true });
            } catch (_) {
              prev.focus();
            }
          });
        }
      }
    },

    closeModal() {
      if (this.submitting) return;
      this.modal = null;
      this.photoFocusNotes = false;
    },

    handleKeydown(e) {
      if (!e) return;
      if (e.key === "Escape") {
        if (this.confirmDialog !== null) {
          e.preventDefault();
          this.resolveConfirm(false);
        } else if (this.modal !== null) {
          e.preventDefault();
          this.closeModal();
        } else if (this.quickActionsOpen) {
          e.preventDefault();
          this.quickActionsOpen = false;
        } else if (this.mobileMenuOpen) {
          e.preventDefault();
          this.mobileMenuOpen = false;
        }
        return;
      }
      if (e.key === "Tab" && this.hasOpenOverlay()) {
        const container = this.activeOverlayEl();
        if (!container) return;
        const focusables = this.overlayFocusableElements(container);
        if (focusables.length === 0) {
          e.preventDefault();
          container.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (e.shiftKey) {
          if (active === first || !container.contains(active)) {
            e.preventDefault();
            last.focus();
          }
        } else if (active === last || !container.contains(active)) {
          e.preventDefault();
          first.focus();
        }
        return;
      }
      if (this.modal === "photo" && this.mediaItems.length > 1) {
        const tag = (document.activeElement && document.activeElement.tagName) || "";
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          this.stepPhoto(-1);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          this.stepPhoto(1);
        }
      }
    },

    async installPWA() {
      if (!this.installPrompt) return;
      this.installPrompt.prompt();
      await this.installPrompt.userChoice;
      this.installPrompt = null;
    },

    toast(message, type = "info") {
      const id = Date.now() + Math.random();
      this.toasts.push({ id, message, type });
      setTimeout(() => {
        this.dismissToast(id);
      }, 4500);
    },

    dismissToast(id) {
      this.toasts = this.toasts.filter((t) => t.id !== id);
    },

    toastIcon(type) {
      if (type === "success") return "checkCircle";
      if (type === "danger" || type === "warning") return "alert";
      return "info";
    },

    userInitials(name) {
      const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
      if (parts.length === 0) return "?";
      if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
      return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
    },

    fmtDate(iso) {
      if (!iso) return "-";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" });
    },

    setDisplayCurrency(curr) {
      const val = ["EUR", "ZAR", "BOTH"].includes(curr) ? curr : "EUR";
      this.displayCurrency = val;
      try { localStorage.setItem("fleetbook_display_currency", val); } catch (_) {}
    },

    setInputCurrency(curr) {
      const val = curr === "ZAR" ? "ZAR" : "EUR";
      this.inputCurrency = val;
      try { localStorage.setItem("fleetbook_input_currency", val); } catch (_) {}
    },

    effectiveRate(rateOverride = null) {
      const r = Number(rateOverride || this.zarPerEur || 20);
      return r > 0 ? r : 20;
    },

    eurToZar(eurVal, rateOverride = null) {
      return Number(eurVal || 0) * this.effectiveRate(rateOverride);
    },

    fmtEurOnly(val) {
      const n = Number(val || 0);
      return n.toLocaleString("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " €";
    },

    fmtZarOnly(val) {
      const n = Number(val || 0);
      return "R " + n.toLocaleString("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    },

    fmtEur(val) {
      if (this.displayCurrency === "ZAR") {
        return this.fmtZarOnly(this.eurToZar(val));
      }
      if (this.displayCurrency === "BOTH") {
        return `${this.fmtEurOnly(val)} · ${this.fmtZarOnly(this.eurToZar(val))}`;
      }
      return this.fmtEurOnly(val);
    },

    fmtCostPerKm(eurPerKm) {
      if (eurPerKm === null || eurPerKm === undefined || eurPerKm === "") return "-";
      const eur = Number(eurPerKm);
      const zar = this.eurToZar(eur);
      if (this.displayCurrency === "ZAR") {
        return `R ${zar.toLocaleString("it-IT", { minimumFractionDigits: 3, maximumFractionDigits: 3 })}/km`;
      }
      if (this.displayCurrency === "BOTH") {
        return `${eur.toLocaleString("it-IT", { minimumFractionDigits: 4, maximumFractionDigits: 4 })} €/km · R ${zar.toLocaleString("it-IT", { minimumFractionDigits: 3, maximumFractionDigits: 3 })}/km`;
      }
      return `${eur.toLocaleString("it-IT", { minimumFractionDigits: 4, maximumFractionDigits: 4 })} €/km`;
    },

    fmtRefuelReceipt(r) {
      if (!r) return "-";
      if (r.original_currency === "ZAR" && r.original_amount) {
        return `${this.fmtZarOnly(r.original_amount)} (${this.fmtEurOnly(r.amount_eur)})`;
      }
      return this.fmtEur(r.amount_eur);
    },

    fmtRefuelUnitPrice(r) {
      if (!r) return "-";
      if (r.original_currency === "ZAR" && r.original_price_per_liter) {
        return `R ${Number(r.original_price_per_liter).toFixed(3)}/L (${Number(r.price_per_liter).toFixed(3)} €/L)`;
      }
      const eur = Number(r.price_per_liter || 0);
      if (this.displayCurrency === "ZAR") {
        return `R ${this.eurToZar(eur).toFixed(3)}/L`;
      }
      if (this.displayCurrency === "BOTH") {
        return `${eur.toFixed(3)} €/L · R ${this.eurToZar(eur).toFixed(3)}/L`;
      }
      return `${eur.toFixed(3)} €/L`;
    },

    previewConvertedAmount(amount, currency, rate) {
      const n = Number(amount);
      if (!n || n <= 0) return "";
      const r = this.effectiveRate(rate);
      if (currency === "ZAR") {
        return `≈ ${this.fmtEurOnly(n / r)} (cambio ${r.toLocaleString("it-IT", { maximumFractionDigits: 4 })} R/€)`;
      }
      return `≈ ${this.fmtZarOnly(n * r)} (cambio ${r.toLocaleString("it-IT", { maximumFractionDigits: 4 })} R/€)`;
    },

    sliceColor(slice, idx = 0) {
      void this.theme;
      const cs = getComputedStyle(document.documentElement);
      const readTok = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
      if (!slice) return readTok("--chart-work", "#0062CC");
      if (slice.kind === "WORK") return readTok("--chart-work", "#0062CC");
      if (slice.kind === "UNATTRIBUTED") return readTok("--chart-unattributed", "#76767B");
      const palette = [
        readTok("--slice-1", "#1E7E34"),
        readTok("--slice-2", "#5856D6"),
        readTok("--slice-3", "#C96A00"),
        readTok("--slice-4", "#00857E"),
        readTok("--slice-5", "#8E3BB5"),
        readTok("--slice-6", "#D41C44"),
        readTok("--slice-7", "#0077B6"),
      ];
      return palette[idx % palette.length];
    },

    tripDuration(startedIso) {
      void this.nowTick;
      if (!startedIso) return "-";
      const diffMin = Math.max(0, Math.floor((Date.now() - new Date(startedIso).getTime()) / 60000));
      const h = Math.floor(diffMin / 60);
      const m = diffMin % 60;
      return h > 0 ? `${h}h ${m}m` : `${m} min`;
    },

    cycleStatusBadge(st) {
      const map = {
        OPEN: { cls: "badge-info", label: "Ciclo in corso" },
        CONSOLIDATED: { cls: "badge-success", label: "Consolidato" },
        ANOMALY: { cls: "badge-danger", label: "Anomalia" },
      };
      return map[st] || this.statusBadge(st);
    },

    tripTypeLabel(t) {
      return { WORK: "Lavoro", PERSONAL: "Svago", UNATTRIBUTED: "Non attribuito" }[t] || t;
    },

    issueCategoryLabel(c) {
      return {
        DAMAGE: "Danno",
        MECHANICAL: "Meccanica",
        WARNING_LIGHT: "Spia accesa",
        TIRES: "Pneumatici",
        CLEANING: "Pulizia",
        OTHER: "Altro",
      }[c] || c;
    },

    issuePriorityBadge(p) {
      return {
        CRITICAL: { cls: "badge-danger", label: "Critica" },
        HIGH: { cls: "badge-danger", label: "Alta" },
        MEDIUM: { cls: "badge-warning", label: "Media" },
        LOW: { cls: "badge-neutral", label: "Bassa" },
      }[p] || { cls: "badge-neutral", label: p };
    },

    budgetCategoryLabel(c) {
      return {
        PERSONAL_POOL: "Gruppo / Budget",
        WORK_FUEL: "Carburante Lavoro",
        MAINTENANCE: "Manutenzione",
        GENERAL: "Generale",
      }[c] || c;
    },

    tabTitle(tabName) {
      return TAB_TITLES[tabName] || "FleetBook";
    },

    reportColLabel(key) {
      const overrides = {
        trip_id: "ID Viaggio",
        trip_number: "Viaggio #",
        segment_id: "Seg. ID",
        segment_index: "Seg.",
        costo_valore: "Importo (€)",
        stato_costo: "Stato Costo",
        km_iniziali: "Km Iniziali",
        km_finali: "Km Finali",
        km_percorsi: "Km Percorsi",
      };
      if (overrides[key]) return overrides[key];
      return String(key || "")
        .replace(/_/g, " ")
        .replace(/\b\w/g, (c) => c.toUpperCase());
    },

    budgetOptionLabel(b) {
      if (!b) return "";
      const vText =
        b.vehicle_names && b.vehicle_names.length
          ? b.vehicle_names.join(", ")
          : b.vehicle_id
            ? b.vehicle_name
            : "";
      return vText ? `${b.name} • ${vText}` : b.name;
    },

    ledgerTypeLabel(t) {
      return {
        FUEL_ADVANCE: "Anticipo rifornimento",
        PERSONAL_CONSUMPTION: "Consumo svago",
        WORK_CONSUMPTION: "Consumo lavoro (Ente)",
        REIMBURSEMENT: "Rimborso ente",
        SETTLEMENT_OUT: "Pag. inviato",
        SETTLEMENT_IN: "Pag. ricevuto",
        COMMON_FUND_DEPOSIT: "Cassa comune",
        REVERSAL: "Storno",
      }[t] || t;
    },

    roleLabel(r) {
      return r === "admin" ? "Amministratore" : "Volontario";
    },

    statusBadge(st) {
      const map = {
        AVAILABLE: { cls: "badge-success", label: "Disponibile" },
        IN_USE: { cls: "badge-warning", label: "In uso" },
        MAINTENANCE: { cls: "badge-danger", label: "Manutenzione" },
        UNAVAILABLE: { cls: "badge-neutral", label: "Non disponibile" },
        ACTIVE: { cls: "badge-info", label: "Attivo" },
        COMPLETED: { cls: "badge-success", label: "Concluso" },
        CANCELLED: { cls: "badge-neutral", label: "Annullato" },
        FORCE_CLOSED: { cls: "badge-warning", label: "Chiuso d'ufficio" },
        CONSOLIDATED: { cls: "badge-success", label: "Definitivo" },
        PROVISIONAL: { cls: "badge-warning", label: "Provvisorio" },
        OPEN: { cls: "badge-danger", label: "Aperta" },
        IN_PROGRESS: { cls: "badge-warning", label: "In lavorazione" },
        RESOLVED: { cls: "badge-success", label: "Risolta" },
        CLOSED: { cls: "badge-neutral", label: "Chiusa" },
        ANOMALY: { cls: "badge-danger", label: "Anomalia" },
        PENDING: { cls: "badge-warning", label: "Da verificare" },
        VERIFIED: { cls: "badge-success", label: "Verificata" },
        FLAGGED: { cls: "badge-danger", label: "Segnalata" },
      };
      return map[st] || { cls: "badge-neutral", label: st };
    },

    fmtShortIsoDate(isoDate) {
      if (!isoDate) return "-";
      const parts = String(isoDate).split("T")[0].split("-");
      if (parts.length !== 3) return isoDate;
      return `${parts[2]}/${parts[1]}/${parts[0]}`;
    },

    rentalChipBadge(rk) {
      if (!rk) return { cls: "badge-neutral", text: "", title: "" };
      const startIt = this.fmtShortIsoDate(rk.rental_start_date);
      const startCompact = startIt.slice(0, 5);
      if (rk.status === "NOT_STARTED") {
        return {
          cls: "badge-neutral",
          text: `Rent dal ${startCompact}`,
          title: `Contratto rent attivo dal ${startIt} (${Number(rk.daily_km_limit).toLocaleString("it-IT")} km/g)`,
        };
      }
      const allowedStr = Number(rk.allowed_km || 0).toLocaleString("it-IT");
      const drivenStr = Number(rk.driven_km || 0).toLocaleString("it-IT");
      const dailyStr = Number(rk.daily_km_limit || 0).toLocaleString("it-IT");
      const roll = Number(rk.rollover_km || 0);
      const rollNote = roll !== 0 ? ` • Rollover: ${roll > 0 ? "+" : ""}${roll.toLocaleString("it-IT")} km` : "";
      const endNote = rk.rental_end_date ? ` • Chiuso il ${this.fmtShortIsoDate(rk.rental_end_date)}` : "";
      const title = `Rent dal ${startIt} • ${rk.elapsed_days} gg × ${dailyStr} km/g${rollNote} = ${allowedStr} km max • Percorsi: ${drivenStr} km${endNote}`;
      if (rk.status === "EXCEEDED") {
        return {
          cls: "badge-danger",
          text: `Eccedenza +${Number(rk.excess_km || 0).toLocaleString("it-IT")} km`,
          title,
        };
      }
      return {
        cls: rk.status === "WARNING" ? "badge-warning" : "badge-success",
        text: `${Number(rk.remaining_km || 0).toLocaleString("it-IT")} km rimasti`,
        title,
      };
    },

    rentalRolloverChip(rk) {
      if (!rk || !rk.rollover_km) return null;
      const roll = Number(rk.rollover_km);
      const sign = roll > 0 ? "+" : "";
      const src = rk.rollover_source === "manual" ? "override manuale" : (rk.replaces_vehicle_name ? `da ${rk.replaces_vehicle_name}` : "da auto precedente");
      return {
        cls: roll >= 0 ? "badge-info" : "badge-warning",
        text: `Rollover ${sign}${roll.toLocaleString("it-IT")} km`,
        title: `Rollover bidirezionale (${src})`,
      };
    },

    get activeBudget() {
      if (!this.activeBudgetId) return null;
      return this.budgets.find((b) => String(b.id) === String(this.activeBudgetId) && b.is_active) || null;
    },

    nextGroupDefaultName() {
      const existingNames = new Set(this.budgets.map((b) => (b.name || "").trim().toLowerCase()));
      let n = Math.max(1, this.budgets.filter((b) => b.is_active).length + 1);
      while (existingNames.has(`gruppo ${n}`)) {
        n += 1;
      }
      return `Gruppo ${n}`;
    },

    orderedDashboardVehicles() {
      const list = [...(this.dashboard.vehicles || [])];
      const ab = this.activeBudget;
      if (!ab) return list;
      const ownedSet = new Set((ab.vehicle_ids || []).map(Number));
      if (ab.vehicle_id) ownedSet.add(Number(ab.vehicle_id));
      if (ownedSet.size === 0) return list;
      return list.sort((a, b) => {
        const aIn = ownedSet.has(Number(a.id)) || Number(a.budget_id) === Number(ab.id);
        const bIn = ownedSet.has(Number(b.id)) || Number(b.budget_id) === Number(ab.id);
        return aIn === bIn ? 0 : (aIn ? -1 : 1);
      });
    },

    vehicleByIdAny(id) {
      if (id === null || id === undefined || id === "") return null;
      const num = Number(id);
      return (this.allVehiclesHistory || []).find((x) => Number(x.id) === num)
        || (this.dashboard?.vehicles || []).find((x) => Number(x.id) === num)
        || null;
    },

    vehiclePredecessorChain(vehicleId) {
      const chain = [];
      const seen = new Set();
      let curr = this.vehicleByIdAny(vehicleId);
      while (curr && !seen.has(Number(curr.id))) {
        seen.add(Number(curr.id));
        chain.push(curr);
        curr = curr.replaces_vehicle_id ? this.vehicleByIdAny(curr.replaces_vehicle_id) : null;
      }
      return chain;
    },

    scopedVehiclesWithHistory() {
      const active = this.orderedDashboardVehicles();
      const activeIds = new Set(active.map((v) => Number(v.id)));
      const ab = this.activeBudget;
      const historyAll = this.allVehiclesHistory || [];
      let archived = [];
      if (!ab) {
        archived = historyAll.filter((v) => !v.is_active && !activeIds.has(Number(v.id)));
      } else {
        const scopedSet = new Set([
          ...activeIds,
          ...(ab.vehicle_ids || []).map(Number),
          ...(ab.vehicle_id ? [Number(ab.vehicle_id)] : []),
        ]);
        [...scopedSet].forEach((vid) => {
          this.vehiclePredecessorChain(vid).forEach((cv) => scopedSet.add(Number(cv.id)));
        });
        archived = historyAll.filter(
          (v) => !v.is_active && (scopedSet.has(Number(v.id)) || Number(v.budget_id) === Number(ab.id) || v.budget_id === null)
        );
      }
      return { active, archived, all: [...active, ...archived] };
    },

    archivedVehiclesCount() {
      return (this.allVehiclesHistory || []).filter((v) => !v.is_active).length;
    },

    revealArchivedVehicles() {
      this.showArchivedVehicles = true;
      this.showAllFleetVehicles = true;
      return this.loadFleet();
    },

    selectedVehicleHasPredecessor(vehicleId) {
      const v = this.vehicleByIdAny(vehicleId);
      return Boolean(v && v.replaces_vehicle_id);
    },

    vehicleSwapTransitionFor(newVehicleId) {
      const newV = this.vehicleByIdAny(newVehicleId);
      if (!newV || !newV.replaces_vehicle_id) return null;
      const oldV = this.vehicleByIdAny(newV.replaces_vehicle_id);
      if (!oldV) return null;
      const rkm = newV.rental_km || null;
      const swapDate = oldV.rental_end_date || newV.rental_start_date || (rkm ? rkm.rental_start_date : null);
      const rolloverKm = rkm && rkm.rollover_km !== undefined && rkm.rollover_km !== null
        ? Number(rkm.rollover_km)
        : null;
      const newStartOdo = newV.rental_start_odometer !== null && newV.rental_start_odometer !== undefined
        ? Number(newV.rental_start_odometer)
        : (rkm && rkm.start_odometer !== undefined && rkm.start_odometer !== null ? Number(rkm.start_odometer) : 0);
      return {
        oldVehicle: oldV,
        newVehicle: newV,
        swapDate,
        oldFinalOdometer: Number(oldV.current_odometer || 0),
        newStartOdometer: newStartOdo,
        rolloverKm,
      };
    },

    _buildSwapTimeline(rows, selectedVehicleId, includeChain, getVehIdFn, itemKeyFn, rowKind) {
      const list = rows || [];
      if (selectedVehicleId && includeChain !== false && this.selectedVehicleHasPredecessor(selectedVehicleId)) {
        const chain = this.vehiclePredecessorChain(selectedVehicleId);
        if (chain.length >= 2) {
          const buckets = new Map();
          chain.forEach((cv) => buckets.set(Number(cv.id), []));
          const overflow = [];
          list.forEach((row) => {
            const vid = Number(getVehIdFn(row));
            if (buckets.has(vid)) buckets.get(vid).push(row);
            else overflow.push(row);
          });
          const hasAnyInChain = chain.some((cv) => (buckets.get(Number(cv.id)) || []).length > 0);
          if (!hasAnyInChain && overflow.length === 0) return [];
          const out = [];
          chain.forEach((cv, idx) => {
            (buckets.get(Number(cv.id)) || []).forEach((row) => {
              out.push({ kind: rowKind, key: itemKeyFn(row), [rowKind]: row, transition: null });
            });
            if (idx < chain.length - 1) {
              const oldV = chain[idx + 1];
              const hasLower = chain.slice(idx + 1).some((lv) => (buckets.get(Number(lv.id)) || []).length > 0);
              if (hasLower || (buckets.get(Number(cv.id)) || []).length > 0) {
                const tr = this.vehicleSwapTransitionFor(cv.id);
                if (tr) {
                  out.push({
                    kind: "swap",
                    key: `swap-${rowKind}-${cv.id}-${oldV.id}`,
                    [rowKind]: null,
                    transition: tr,
                  });
                }
              }
            }
          });
          overflow.forEach((row) => {
            out.push({ kind: rowKind, key: itemKeyFn(row), [rowKind]: row, transition: null });
          });
          return out;
        }
      }

      const successorByOldId = new Map();
      const scopedAll = this.scopedVehiclesWithHistory().all;
      const scopedSet = new Set(scopedAll.map((v) => Number(v.id)));
      scopedAll.forEach((v) => {
        if (v.replaces_vehicle_id && scopedSet.has(Number(v.replaces_vehicle_id))) {
          const oldId = Number(v.replaces_vehicle_id);
          if (!successorByOldId.has(oldId) || v.is_active) {
            successorByOldId.set(oldId, v);
          }
        }
      });

      const out = [];
      const emittedNewIds = new Set();
      list.forEach((row) => {
        const vid = Number(getVehIdFn(row));
        const succ = !selectedVehicleId ? successorByOldId.get(vid) : null;
        if (succ && !emittedNewIds.has(Number(succ.id))) {
          const tr = this.vehicleSwapTransitionFor(succ.id);
          if (tr) {
            emittedNewIds.add(Number(succ.id));
            out.push({
              kind: "swap",
              key: `swap-${rowKind}-${succ.id}-${vid}`,
              [rowKind]: null,
              transition: tr,
            });
          }
        }
        out.push({ kind: rowKind, key: itemKeyFn(row), [rowKind]: row, transition: null });
      });
      return out;
    },

    tripsTimelineItems() {
      return this._buildSwapTimeline(
        this.filteredTrips(),
        this.tripFilters.vehicle_id,
        this.tripFilters.include_chain,
        (t) => t.vehicle_id,
        (t) => `t-${t.id}`,
        "trip"
      );
    },

    cyclesTimelineItems() {
      return this._buildSwapTimeline(
        this.cycles || [],
        this.refuelFilters.vehicle_id,
        this.refuelFilters.include_chain,
        (c) => c.vehicle_id,
        (c) => `c-${c.id}`,
        "cycle"
      );
    },

    refuelsTimelineItems() {
      return this._buildSwapTimeline(
        this.refuels || [],
        this.refuelFilters.vehicle_id,
        this.refuelFilters.include_chain,
        (r) => r.vehicle_id,
        (r) => `r-${r.id}`,
        "refuel"
      );
    },

    groupNameById(budgetId) {
      if (!budgetId) return "";
      const b = this.budgets.find((x) => Number(x.id) === Number(budgetId));
      return b ? b.name : "";
    },

    vehicleGroupLabel(v) {
      if (!v) return "";
      if (v.budget_name) return v.budget_name;
      if (v.budget_id) return this.groupNameById(v.budget_id);
      const matched = this.budgets.find(
        (b) => b.is_active && ((b.vehicle_ids || []).map(Number).includes(Number(v.id)) || Number(b.vehicle_id) === Number(v.id))
      );
      return matched ? matched.name : "";
    },

    budgetVehiclesSummary(b) {
      if (!b) return "Nessun veicolo";
      if (Array.isArray(b.vehicle_names) && b.vehicle_names.length > 0) {
        return b.vehicle_names.join(", ");
      }
      if (b.vehicle_id && b.vehicle_name) return b.vehicle_name;
      return "Nessun veicolo assegnato";
    },

    isUserMemberOfGroup(budgetId) {
      return (this.user.budget_ids || []).map(Number).includes(Number(budgetId));
    },

    isUserDefaultGroup(budgetId) {
      return Boolean(this.user.default_budget_id && Number(this.user.default_budget_id) === Number(budgetId));
    },

    sessionBudgetKey() {
      return `fleetbook_session_budget_id_${this.user.id}`;
    },

    isMemberOfActiveGroup(uid) {
      const ab = this.activeBudget;
      if (!ab || !Array.isArray(ab.member_ids)) return true;
      return ab.member_ids.map(Number).includes(Number(uid));
    },

    userGroupRelation(u) {
      if (!u) return "neutral";
      const mySet = new Set((this.user.budget_ids || []).map(Number));
      if (mySet.size === 0 && this.activeBudgetId) {
        mySet.add(Number(this.activeBudgetId));
      }
      if (mySet.size === 0) return "neutral";
      const uGroups = (u.budget_ids || []).map(Number);
      if (Number(u.id) === Number(this.user.id) || uGroups.some((gid) => mySet.has(gid))) {
        return "same";
      }
      if (uGroups.length > 0) return "other";
      return "unassigned";
    },

    userOptionClass(u) {
      const rel = this.userGroupRelation(u);
      if (rel === "same") return "opt-same-group";
      if (rel === "other") return "opt-other-group";
      if (rel === "unassigned") return "opt-unassigned";
      return "";
    },

    selectUserGroupClass(userId) {
      if (!userId) return "";
      const u = (this.activeUsers || []).find((x) => Number(x.id) === Number(userId));
      const rel = this.userGroupRelation(u);
      if (rel === "same") return "select-user-same";
      if (rel === "other") return "select-user-other";
      return "";
    },

    userOptionLabel(u) {
      if (!u) return "";
      const rel = this.userGroupRelation(u);
      if (rel === "same") return `${u.full_name} · Mio gruppo`;
      if (rel === "other") {
        const gLabel = u.budget_names && u.budget_names.length ? u.budget_names.join(", ") : "altro gruppo";
        return `${u.full_name} · ${gLabel}`;
      }
      if (rel === "unassigned") return `${u.full_name} · Nessun gruppo`;
      return u.full_name;
    },

    sortedActiveUsers() {
      const rank = { same: 0, neutral: 0, other: 1, unassigned: 2 };
      return [...(this.activeUsers || [])].sort((a, b) => {
        const ra = rank[this.userGroupRelation(a)] ?? 3;
        const rb = rank[this.userGroupRelation(b)] ?? 3;
        if (ra !== rb) return ra - rb;
        return String(a.full_name || "").localeCompare(String(b.full_name || ""), "it");
      });
    },

    sortedPassengersFor(driverId) {
      const dId = driverId ? Number(driverId) : null;
      return this.sortedActiveUsers().filter((x) => dId === null || Number(x.id) !== dId);
    },

    budgetQs(extra = {}) {
      const params = new URLSearchParams();
      if (this.activeBudgetId) params.set("budget_id", this.activeBudgetId);
      Object.entries(extra).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
      });
      const qs = params.toString();
      return qs ? `?${qs}` : "";
    },

    async selectActiveBudget(id) {
      if (id === "__NEW__") {
        this.$nextTick(() => {
          const cur = this.activeBudget ? String(this.activeBudget.id) : "";
          this.activeBudgetId = cur;
        });
        if (this.isAdmin) this.openBudgetModal();
        return;
      }
      const nextId = id ? String(id) : "";
      this.activeBudgetId = nextId;
      try {
        sessionStorage.setItem(this.sessionBudgetKey(), nextId || "__ALL__");
      } catch (_) {}
      this.reportFilters.budget_id = nextId;
      if (nextId) {
        this.reportFilters.user_id = "";
      }
      await this.loadAll();
      if (String(this.activeBudgetId || "") !== nextId) return;
      if (this.tab === "reports") {
        await this.loadReportPreview();
      }
      const b = this.activeBudget;
      this.toast(b ? `Account attivo: ${b.name}` : "Vista globale: tutti i gruppi", "info");
    },

    downloadActiveBudgetStatementPdf() {
      if (!this.activeBudgetId) return;
      window.open(`/api/reports/statement/pdf?budget_id=${encodeURIComponent(this.activeBudgetId)}`, "_blank");
    },

    pathForTab(tabName) {
      return TAB_PATHS[tabName] || "/";
    },

    tabFromPath(pathname) {
      const clean = (pathname || "/").replace(/\/+$/, "") || "/";
      const found = PATH_TABS[clean] || "dashboard";
      return (found === "admin" && !this.isAdmin) ? "dashboard" : found;
    },

    updateDocumentTitle(tabName) {
      const label = TAB_TITLES[tabName] || "FleetBook";
      document.title = `${label} — FleetBook`;
    },

    navigateTab(event, nextTab) {
      if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0)) {
        return;
      }
      if (event) event.preventDefault();
      this.switchTab(nextTab);
    },

    async switchTab(nextTab, opts = {}) {
      const pushHistory = opts.pushHistory !== false;
      if (nextTab === "admin" && !this.isAdmin) {
        nextTab = "dashboard";
      }
      this.mobileMenuOpen = false;
      this.quickActionsOpen = false;
      const targetPath = this.pathForTab(nextTab);
      if (pushHistory && (nextTab !== this.tab || window.location.pathname !== targetPath)) {
        try {
          window.history.pushState({ tab: nextTab }, "", targetPath);
        } catch (_) {}
        try {
          window.scrollTo(0, 0);
        } catch (_) {}
      }
      if (nextTab !== "dashboard") {
        this.destroyCharts();
      }
      this.tab = nextTab;
      this.updateDocumentTitle(nextTab);
      if (nextTab === "dashboard") {
        await this.loadDashboard();
      } else if (nextTab === "fleet") {
        await this.loadFleet();
      } else if (nextTab === "trips") {
        await Promise.all([this.loadTrips(), this.loadAnomalies()]);
      } else if (nextTab === "refuels") {
        await this.loadRefuels();
      } else if (nextTab === "photos") {
        await this.loadMedia();
      } else if (nextTab === "accounting") {
        await this.loadAccounting();
      } else if (nextTab === "issues") {
        await this.loadIssues();
      } else if (nextTab === "reports") {
        await this.loadReportPreview();
      } else if (nextTab === "admin" && this.isAdmin) {
        await this.loadAdminData();
      } else if (nextTab === "profile") {
        await Promise.all([this.refreshOutbox(), this.loadPersonalOverview(), this.loadNotifications(), this.initPushState()]);
      }
    },

    async loadAll() {
      const seq = ++this._loadSeq;
      this.loading = true;
      try {
        await Promise.all([
          this.loadDashboard(),
          this.loadFleet(),
          this.loadAllVehicles(),
          this.loadActiveUsers(),
          this.loadAccounting(),
          this.loadPersonalOverview(),
          this.loadTrips(),
          this.loadConvoys(),
          this.loadRefuels(),
          this.loadIssues(),
          this.loadMedia(),
          this.loadNotifications(),
        ]);
        this.initPushState();
        if (this.isAdmin) {
          await Promise.all([this.loadAnomalies(), this.loadAdminData()]);
        }
      } finally {
        if (seq === this._loadSeq) {
          this.loading = false;
          this.initialLoading = false;
        }
      }
    },

    async fetchWithCache(cacheKey, apiPath) {
      if (this.online) {
        try {
          const data = await window.SCUApi.request("GET", apiPath);
          await window.SCUDB.setCache(cacheKey, data);
          return data;
        } catch (err) {
          const cached = await window.SCUDB.getCache(cacheKey);
          if (cached) return cached;
          throw err;
        }
      }
      const cached = await window.SCUDB.getCache(cacheKey);
      if (cached) return cached;
      throw new Error("Dato non disponibile offline");
    },

    async loadDashboard() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const qs = this.budgetQs();
        const res = await this.fetchWithCache("dashboard" + qs, "/api/dashboard" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.dashboard = res;
        if (res && res.currency && res.currency.zar_per_eur) {
          const parsedRate = Number(res.currency.zar_per_eur);
          if (parsedRate > 0) this.zarPerEur = parsedRate;
        }
        this.$nextTick(() => this.renderCharts());
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    async loadFleet() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const extra = this.showArchivedVehicles ? { include_inactive: "true" } : {};
        let qs = "";
        if (this.showAllFleetVehicles) {
          const p = new URLSearchParams(extra);
          qs = p.toString() ? `?${p.toString()}` : "";
        } else {
          qs = this.budgetQs(extra);
        }
        const res = await this.fetchWithCache("fleet" + qs, "/api/vehicles" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.fleetVehicles = res;
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    async loadAllVehicles() {
      try {
        const [activeList, fullHistory] = await Promise.all([
          this.fetchWithCache("allVehicles", "/api/vehicles"),
          this.fetchWithCache("allVehiclesHistory", "/api/vehicles?include_inactive=true"),
        ]);
        this.allVehicles = activeList;
        this.allVehiclesHistory = fullHistory;
      } catch (_) {}
    },

    async loadConvoys() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const qs = this.budgetQs();
        const res = await this.fetchWithCache("convoys" + qs, "/api/convoys" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.convoys = res;
      } catch (_) {}
    },

    activeConvoys() {
      return (this.convoys || []).filter((c) => c.is_active);
    },

    async loadPersonalOverview() {
      try {
        this.personalOverview = await this.fetchWithCache("personalOverview", "/api/accounting/personal-overview");
      } catch (_) {}
    },

    async loadActiveUsers() {
      try {
        this.activeUsers = await this.fetchWithCache("activeUsers", "/api/users/active-list");
      } catch (_) {}
    },

    async loadTrips() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const params = new URLSearchParams();
        if (this.tripFilters.vehicle_id) {
          params.set("vehicle_id", this.tripFilters.vehicle_id);
          if (this.tripFilters.include_chain === false) params.set("include_chain", "false");
        }
        if (this.tripFilters.status) params.set("trip_status", this.tripFilters.status);
        if (this.tripFilters.trip_type) params.set("trip_type", this.tripFilters.trip_type);
        if (this.tripFilters.driver_id) params.set("driver_id", this.tripFilters.driver_id);
        if (this.tripFilters.date_from) params.set("date_from", this.tripFilters.date_from + "T00:00:00");
        if (this.tripFilters.date_to) params.set("date_to", this.tripFilters.date_to + "T23:59:59");
        if (this.activeBudgetId) params.set("budget_id", this.activeBudgetId);
        params.set("limit", "200");
        const qs = params.toString() ? `?${params.toString()}` : "";
        const res = await this.fetchWithCache("trips" + qs, "/api/trips" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.trips = res;
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    filteredTrips() {
      const q = (this.tripFilters.search || "").trim().toLowerCase();
      if (!q) return this.trips || [];
      return (this.trips || []).filter((t) => {
        if ((t.notes || "").toLowerCase().includes(q)) return true;
        if ((t.driver_name || "").toLowerCase().includes(q)) return true;
        if ((t.driver_names || []).join(" ").toLowerCase().includes(q)) return true;
        return (t.segments || []).some((s) =>
          (s.origin || "").toLowerCase().includes(q)
          || (s.destination || "").toLowerCase().includes(q)
          || (s.driver_name || "").toLowerCase().includes(q)
          || (s.notes || "").toLowerCase().includes(q)
        );
      });
    },

    tripsSummary() {
      const list = this.filteredTrips();
      let totalKm = 0;
      let workKm = 0;
      let personalKm = 0;
      let totalCostEur = 0;
      list.forEach((t) => {
        (t.segments || []).forEach((s) => {
          const km = Number(s.distance_km || 0);
          totalKm += km;
          if (s.trip_type === "WORK") workKm += km;
          else if (s.trip_type === "PERSONAL") personalKm += km;
          if (s.total_cost !== null && s.total_cost !== undefined) {
            totalCostEur += Number(s.total_cost);
          }
        });
      });
      return { count: list.length, totalKm, workKm, personalKm, totalCostEur };
    },

    segmentPerPersonCost(seg) {
      if (!seg || seg.trip_type !== "PERSONAL") return null;
      const ownOcc = 1 + ((seg.passenger_ids && seg.passenger_ids.length) || 0);
      const occ = (seg.convoy_id && seg.convoy_participants_count && seg.convoy_participants_count >= 2)
        ? Number(seg.convoy_participants_count)
        : ownOcc;
      if (occ < 2) return null;
      const base = seg.total_cost !== null && seg.total_cost !== undefined
        ? Number(seg.total_cost)
        : (seg.estimated_cost !== null && seg.estimated_cost !== undefined ? Number(seg.estimated_cost) : null);
      if (base === null) return null;
      return base / occ;
    },

    async loadAnomalies() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const qs = this.budgetQs({ only_open: "true" });
        const res = await this.fetchWithCache("anomalies" + qs, "/api/vehicles/anomalies" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.anomalies = res;
      } catch (_) {}
    },

    async loadRefuels() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const extra = this.refuelFilters.vehicle_id ? { vehicle_id: this.refuelFilters.vehicle_id } : {};
        if (this.refuelFilters.vehicle_id && this.refuelFilters.include_chain === false) {
          extra.include_chain = "false";
        }
        const rq = this.budgetQs(extra);
        const [r, c] = await Promise.all([
          this.fetchWithCache("refuels" + rq, "/api/refuels" + rq),
          this.fetchWithCache("cycles" + rq, "/api/refuels/cycles" + rq),
        ]);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.refuels = r;
        this.cycles = c;
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    refuelsKpiSummary() {
      const list = this.refuels || [];
      let totalEur = 0;
      let totalLiters = 0;
      list.forEach((r) => {
        totalEur += Number(r.amount_eur || 0);
        totalLiters += Number(r.liters || 0);
      });
      const avgPricePerLiterEur = totalLiters > 0 ? (totalEur / totalLiters) : null;
      let consKm = 0;
      let consLit = 0;
      (this.cycles || []).forEach((c) => {
        if (c.status === "CONSOLIDATED" && Number(c.total_km || 0) > 0 && Number(c.total_liters || 0) > 0) {
          consKm += Number(c.total_km);
          consLit += Number(c.total_liters);
        }
      });
      const avgKmPerLiter = consLit > 0 ? (consKm / consLit) : null;
      const avgLitersPer100km = consKm > 0 ? ((consLit / consKm) * 100) : null;
      return {
        count: list.length,
        totalEur,
        totalLiters,
        avgPricePerLiterEur,
        avgKmPerLiter,
        avgLitersPer100km,
      };
    },

    async loadAccounting() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const bqs = this.showInactiveBudgets ? "?include_inactive=true" : "";
        const sqs = this.budgetQs();
        const [gs, led, setts, bgs] = await Promise.all([
          this.fetchWithCache("groupSummary" + sqs, "/api/accounting/group-summary" + sqs),
          this.fetchWithCache("ledger" + sqs, "/api/accounting/ledger" + sqs),
          this.fetchWithCache("settlements" + sqs, "/api/accounting/settlements" + sqs),
          this.fetchWithCache("budgets" + bqs, "/api/budgets" + bqs),
        ]);
        this.budgets = bgs;
        const myActiveGroups = bgs
          .filter((b) => b.is_active && (b.member_ids || []).map(Number).includes(Number(this.user.id)))
          .sort((a, b) => Number(a.id) - Number(b.id));
        this.user.budget_ids = myActiveGroups.map((b) => b.id);
        this.user.budget_names = myActiveGroups.map((b) => b.name);
        this.user.default_budget_id = myActiveGroups.length ? myActiveGroups[0].id : null;
        if (this.activeBudgetId && !bgs.some((b) => String(b.id) === String(this.activeBudgetId) && b.is_active)) {
          const fallbackId = this.user.default_budget_id ? String(this.user.default_budget_id) : "";
          this.activeBudgetId = fallbackId;
          try {
            sessionStorage.setItem(this.sessionBudgetKey(), fallbackId || "__ALL__");
          } catch (_) {}
        }
        if (this.activeBudgetId && !this.reportFilters.budget_id) {
          this.reportFilters.budget_id = this.activeBudgetId;
        }
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.groupSummary = gs;
        this.ledger = led;
        this.settlements = setts;
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    async loadMedia() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const p = new URLSearchParams();
        if (this.activeBudgetId) p.set("budget_id", this.activeBudgetId);
        if (this.mediaFilters.review_status) p.set("review_status", this.mediaFilters.review_status);
        if (this.mediaFilters.entity_type) p.set("entity_type", this.mediaFilters.entity_type);
        if (this.mediaFilters.vehicle_id) {
          p.set("vehicle_id", this.mediaFilters.vehicle_id);
          if (this.mediaFilters.include_chain === false) p.set("include_chain", "false");
        }
        if (this.mediaFilters.uploaded_by_id) p.set("uploaded_by_id", this.mediaFilters.uploaded_by_id);
        const qs = p.toString() ? `?${p.toString()}` : "";
        const res = await this.fetchWithCache("media" + qs, "/api/media" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.mediaItems = res.items || [];
        this.mediaCounts = res.counts || { total: 0, pending: 0, verified: 0, flagged: 0 };
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    async loadIssues() {
      const reqBudgetId = String(this.activeBudgetId || "");
      try {
        const extra = {};
        if (this.issueFilters.vehicle_id) extra.vehicle_id = this.issueFilters.vehicle_id;
        if (this.issueFilters.status) extra.issue_status = this.issueFilters.status;
        const qs = this.budgetQs(extra);
        const res = await this.fetchWithCache("issues" + qs, "/api/issues" + qs);
        if (String(this.activeBudgetId || "") !== reqBudgetId) return;
        this.issues = res;
      } catch (err) {
        if (String(this.activeBudgetId || "") === reqBudgetId) {
          this.toast(err.message, "danger");
        }
      }
    },

    filteredLedger() {
      const uid = this.ledgerFilters.user_id ? String(this.ledgerFilters.user_id) : "";
      const etype = this.ledgerFilters.entry_type || "";
      const q = (this.ledgerFilters.search || "").trim().toLowerCase();
      return (this.ledger || []).filter((e) => {
        if (uid && String(e.user_id || "") !== uid) return false;
        if (etype && e.entry_type !== etype) return false;
        if (q && !(e.description || "").toLowerCase().includes(q) && !(e.user_name || "").toLowerCase().includes(q)) return false;
        return true;
      });
    },

    async loadNotifications() {
      try {
        const res = await this.fetchWithCache("notifications", "/api/notifications");
        this.notifications = res.items || [];
        this.unreadNotificationsCount = Number(res.unread_count || 0);
      } catch (_) {}
    },

    async markNotificationRead(id) {
      if (!this.online) return;
      try {
        await window.SCUApi.request("POST", `/api/notifications/${id}/read`);
        await this.loadNotifications();
      } catch (_) {}
    },

    async markAllNotificationsRead() {
      if (!this.online) return;
      try {
        await window.SCUApi.request("POST", "/api/notifications/read-all");
        await this.loadNotifications();
        this.toast("Tutte le notifiche segnate come lette", "success");
      } catch (err) {
        this.toast(err.message, "danger");
      }
    },

    urlBase64ToUint8Array(base64String) {
      const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
      const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
      const rawData = window.atob(base64);
      const outputArray = new Uint8Array(rawData.length);
      for (let i = 0; i < rawData.length; ++i) {
        outputArray[i] = rawData.charCodeAt(i);
      }
      return outputArray;
    },

    async initPushState() {
      const ua = navigator.userAgent || "";
      const isIos = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      const isStandalone = window.matchMedia?.("(display-mode: standalone)").matches || window.navigator.standalone === true;
      const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
      this.pushState.isIosNeedsInstall = isIos && !isStandalone;
      this.pushState.supported = supported;
      this.pushState.permission = "Notification" in window ? Notification.permission : "unsupported";
      if (!supported) return;
      try {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        this.pushState.subscribed = Boolean(sub);
      } catch (_) {
        this.pushState.subscribed = false;
      }
      if (this.online) {
        try {
          const cfg = await window.SCUApi.request("GET", "/api/notifications/push/config");
          this.pushState.subscribedCount = Number(cfg.subscribed_count || 0);
        } catch (_) {}
      }
    },

    async enablePushNotifications() {
      if (this.pushState.busy) return;
      if (!this.pushState.supported) {
        this.toast("Push non supportate su questo browser. Installa la PWA o usa Chrome/Safari aggiornati.", "warning");
        return;
      }
      this.pushState.busy = true;
      try {
        const perm = await Notification.requestPermission();
        this.pushState.permission = perm;
        if (perm !== "granted") {
          this.toast("Permesso notifiche negato sul dispositivo", "warning");
          return;
        }
        const cfg = await window.SCUApi.request("GET", "/api/notifications/push/config");
        const reg = await navigator.serviceWorker.ready;
        let sub = await reg.pushManager.getSubscription();
        if (!sub) {
          sub = await reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: this.urlBase64ToUint8Array(cfg.vapid_public_key),
          });
        }
        const json = sub.toJSON();
        await window.SCUApi.request("POST", "/api/notifications/push/subscribe", {
          endpoint: sub.endpoint,
          keys: {
            p256dh: json.keys?.p256dh || "",
            auth: json.keys?.auth || "",
          },
        });
        this.pushState.subscribed = true;
        await this.initPushState();
        this.toast("Notifiche PWA attivate su questo dispositivo", "success");
      } catch (err) {
        this.toast("Attivazione notifiche fallita: " + err.message, "danger");
      } finally {
        this.pushState.busy = false;
      }
    },

    async disablePushNotifications() {
      if (this.pushState.busy) return;
      this.pushState.busy = true;
      try {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          await window.SCUApi.request("POST", "/api/notifications/push/unsubscribe", {
            endpoint: sub.endpoint,
          }).catch(() => {});
          await sub.unsubscribe();
        }
        this.pushState.subscribed = false;
        await this.initPushState();
        this.toast("Notifiche PWA disattivate su questo dispositivo", "info");
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.pushState.busy = false;
      }
    },

    async sendTestPush() {
      if (this.pushState.busy) return;
      this.pushState.busy = true;
      try {
        const res = await window.SCUApi.request("POST", "/api/notifications/push/test");
        this.toast(`Notifica di prova inviata (${res.sent} dispositivo/i raggiunti)`, "success");
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.pushState.busy = false;
      }
    },

    async loadAdminData() {
      if (!this.isAdmin || !this.online) return;
      try {
        const [u, a, s, diag] = await Promise.all([
          window.SCUApi.request("GET", "/api/users"),
          window.SCUApi.request("GET", "/api/admin/audit-logs"),
          window.SCUApi.request("GET", "/api/admin/settings"),
          window.SCUApi.request("GET", "/api/admin/db-diagnostics").catch(() => null),
        ]);
        this.allUsers = u;
        this.auditLogs = a;
        this.settingsData = s;
        if (diag) this.dbDiagnostics = diag;
        if (s && s.zar_per_eur) {
          const parsedRate = Number(s.zar_per_eur);
          if (parsedRate > 0) this.zarPerEur = parsedRate;
        }
      } catch (_) {}
    },

    async loadDbDiagnostics() {
      if (!this.isAdmin || !this.online) return;
      this.dbRepairBusy = true;
      try {
        this.dbDiagnostics = await window.SCUApi.request("GET", "/api/admin/db-diagnostics");
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.dbRepairBusy = false;
      }
    },

    async runDbRepair() {
      if (!this.isAdmin || this.dbRepairBusy) return;
      const ok = await this.openConfirm({
        title: "Ripara & Riallinea Database",
        message: "Eseguire la pulizia di eventuali segmenti orfani, riconciliazione anomalie già coperte, rinumerazione viaggi per km e ricalcolo completo di cicli/contabilità?",
        confirmLabel: "Ripara ora",
        tone: "primary",
      });
      if (!ok) return;
      this.dbRepairBusy = true;
      try {
        const res = await window.SCUApi.request("POST", "/api/admin/db-repair");
        this.dbRepairResult = res.fixed || null;
        this.dbDiagnostics = res.diagnostics_after || null;
        this.toast("Database riparato e riallineato con successo", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.dbRepairBusy = false;
      }
    },

    async refreshOutbox() {
      this.outbox = await window.SCUDB.listOutbox();
    },

    async syncNow(silent = false) {
      if (!this.online) {
        if (!silent) this.toast("Sei offline: sincronizzazione rimandata", "warning");
        return;
      }
      const res = await window.SCUSync.flushQueue(() => this.refreshOutbox());
      await this.refreshOutbox();
      if (res.synced > 0) {
        this.toast(`${res.synced} operazione/i sincronizzata/e`, "success");
        await this.loadAll();
      } else if (res.errors > 0 && !silent) {
        this.toast(`${res.errors} operazione/i con errore di sincronizzazione`, "danger");
      }
    },

    async removeOutboxItem(id) {
      await window.SCUDB.deleteOutbox(id);
      await this.refreshOutbox();
    },

    destroyCharts() {
      if (this.chartInstance) {
        try {
          this.chartInstance.destroy();
        } catch (_) {}
        this.chartInstance = null;
      }
    },

    renderCharts() {
      this.destroyCharts();
      if (this.tab !== "dashboard") return;
      const el = document.getElementById("kmChart");
      if (!el || !el.isConnected || !el.offsetParent || typeof Chart === "undefined") return;
      const workKm = this.dashboard.charts?.km_split?.work || 0;
      const persKm = this.dashboard.charts?.km_split?.personal || 0;
      if (workKm === 0 && persKm === 0) return;
      const cs = getComputedStyle(document.documentElement);
      const textColor = cs.getPropertyValue("--text-muted").trim() || "#6E6E73";
      const workColor = cs.getPropertyValue("--primary").trim() || "#007AFF";
      const persColor = cs.getPropertyValue("--success-solid").trim() || "#34C759";
      const bgCard = cs.getPropertyValue("--bg-elevated").trim() || "#FFFFFF";
      const fontSans = cs.getPropertyValue("--font-sans").trim() || "system-ui, sans-serif";
      try {
        this.chartInstance = new Chart(el, {
          type: "doughnut",
          data: {
            labels: ["Lavoro (km)", "Svago (km)"],
            datasets: [{
              data: [workKm, persKm],
              backgroundColor: [workColor, persColor],
              borderColor: bgCard,
              borderWidth: 3,
              borderRadius: 6,
              hoverOffset: 4,
            }],
          },
          options: {
            animation: false,
            responsive: true,
            maintainAspectRatio: false,
            cutout: "68%",
            plugins: {
              legend: {
                position: "bottom",
                labels: { color: textColor, usePointStyle: true, padding: 14, font: { family: fontSans, size: 12, weight: "600" } },
              },
              tooltip: {
                callbacks: {
                  label(ctx) {
                    const val = Number(ctx.parsed || 0);
                    const total = (workKm + persKm) || 1;
                    const pct = Math.round((val / total) * 100);
                    return ` ${val.toLocaleString("it-IT")} km (${pct}%)`;
                  },
                },
              },
            },
          },
        });
      } catch (_) {
        this.chartInstance = null;
      }
    },

    // Gestione acquisizione + compressione foto cruscotto / scontrino
    clearFormPhoto(targetObj, fieldName = "photo") {
      if (!targetObj || !targetObj[fieldName]) return;
      const oldUrl = targetObj[fieldName].previewUrl;
      if (oldUrl && String(oldUrl).startsWith("blob:")) {
        try { URL.revokeObjectURL(oldUrl); } catch (_) {}
      }
      targetObj[fieldName] = null;
    },

    async handlePhotoSelect(event, targetForm) {
      const file = event.target && event.target.files && event.target.files[0];
      if (!file) return;
      try {
        const compressed = await window.SCUMedia.compressImage(file);
        this.clearFormPhoto(targetForm, "photo");
        targetForm.photo = compressed;
        this.toast(`Foto ottimizzata: ${compressed.sizeKB} KB (${compressed.width}×${compressed.height}px)`, "info");
      } catch (err) {
        this.toast("Impossibile elaborare la foto: " + err.message, "danger");
      } finally {
        if (event && event.target) event.target.value = "";
      }
    },

    isTripDriverOrAdmin(t) {
      if (this.isAdmin) return true;
      if (!t || !this.user) return false;
      const uid = Number(this.user.id);
      if (Number(t.driver_id) === uid) return true;
      if (Array.isArray(t.driver_ids) && t.driver_ids.map(Number).includes(uid)) return true;
      return (t.segments || []).some((s) => s.status !== "CANCELLED" && Number(s.driver_id) === uid);
    },

    activeSegmentOf(trip) {
      if (!trip || !Array.isArray(trip.segments) || !trip.segments.length) return null;
      return trip.segments.find((s) => s.status === "ACTIVE") || trip.segments[trip.segments.length - 1];
    },

    formatSegmentPassengers(seg) {
      if (!seg || seg.is_unattributed_gap) return "Non attribuito";
      if (seg.passenger_names && seg.passenger_names.length) {
        return seg.passenger_names.join(", ");
      }
      return "Solo guidatore";
    },

    formatSegmentOccupants(seg) {
      if (seg.is_unattributed_gap) return "Non attribuito";
      const parts = [];
      if (seg.driver_name && seg.driver_name !== "Non attribuito") {
        parts.push(`${seg.driver_name} (Guid.)`);
      }
      if (seg.passenger_names && seg.passenger_names.length) {
        parts.push(...seg.passenger_names);
      }
      if (!parts.length) return "-";
      return `${parts.join(", ")} (${parts.length} a bordo)`;
    },

    userNameById(uid) {
      if (!uid) return "Nessuno selezionato";
      const found = this.activeUsers.find((u) => Number(u.id) === Number(uid));
      return found ? found.full_name : "Nessuno selezionato";
    },

    toLocalInputDT(d = new Date()) {
      const pad = (n) => String(n).padStart(2, "0");
      return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
    },

    isoToLocalInputDT(iso) {
      if (!iso) return this.toLocalInputDT(new Date());
      const d = new Date(iso);
      if (isNaN(d.getTime())) return this.toLocalInputDT(new Date());
      return this.toLocalInputDT(d);
    },

    togglePax(arr, uid) {
      const n = Number(uid);
      const idx = arr.findIndex((x) => Number(x) === n);
      if (idx >= 0) arr.splice(idx, 1);
      else arr.push(n);
    },

    // --- Apertura Modali ---
    availableVehicles() {
      return this.orderedDashboardVehicles().filter((v) => v.status === "AVAILABLE");
    },

    openQuickAction(action) {
      this.quickActionsOpen = false;
      this.mobileMenuOpen = false;
      if (action === "startTrip") return this.openStartTripModal();
      if (action === "retroTrip") return this.openRetroTripModal();
      if (action === "refuel") return this.openRefuelModal();
      if (action === "issue") return this.openIssueModal();
    },

    openStartTripModal(vehicle = null) {
      let target = vehicle;
      let allowPick = false;
      if (!target) {
        const avail = this.availableVehicles();
        if (avail.length === 0) {
          this.toast("Nessun veicolo disponibile al momento.", "warning");
          return;
        }
        target = avail[0];
        allowPick = avail.length > 1;
      }
      this.startForm = {
        vehicle_id: String(target.id),
        vehicle_label: `${target.name} (${target.plate})`,
        allowVehiclePick: allowPick,
        driver_id: "",
        start_odometer: target.current_odometer,
        trip_type: "WORK",
        origin: "Sede",
        destination: "",
        passenger_ids: [],
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : "",
        notes: "",
        photo: null,
        convoy_mode: "none",
        convoy_id: "",
        convoy_name: "",
      };
      this.modal = "startTrip";
    },

    onStartConvoyIdChange() {
      const cid = Number(this.startForm.convoy_id);
      const found = (this.convoys || []).find((c) => Number(c.id) === cid);
      if (found && !String(this.startForm.destination || "").trim() && found.destination) {
        this.startForm.destination = found.destination;
      }
    },

    startConvoyDuplicateWarning() {
      if (this.startForm.convoy_mode !== "join" || !this.startForm.convoy_id) return "";
      const found = (this.convoys || []).find((c) => Number(c.id) === Number(this.startForm.convoy_id));
      if (!found || !Array.isArray(found.participant_ids)) return "";
      const existing = new Set(found.participant_ids.map(Number));
      const picked = [Number(this.startForm.driver_id), ...(this.startForm.passenger_ids || []).map(Number)].filter(Boolean);
      const dups = picked.filter((uid) => existing.has(uid)).map((uid) => this.userNameById(uid));
      if (dups.length === 0) return "";
      return `Attenzione: ${dups.join(", ")} risultano già su un'altra auto di questo convoglio.`;
    },

    onStartVehicleChange() {
      const v = this.orderedDashboardVehicles().find((x) => String(x.id) === String(this.startForm.vehicle_id));
      if (!v) return;
      this.startForm.start_odometer = v.current_odometer;
      this.startForm.vehicle_label = `${v.name} (${v.plate})`;
    },

    onStartDriverChange() {
      const drvId = Number(this.startForm.driver_id);
      if (!drvId) return;
      this.startForm.passenger_ids = (this.startForm.passenger_ids || []).filter((id) => Number(id) !== drvId);
    },

    openStopTripModal(trip) {
      const seg = this.activeSegmentOf(trip);
      const currDriverId = seg && seg.driver_id ? String(seg.driver_id) : (trip.driver_id ? String(trip.driver_id) : "");
      this.stopTripTarget = {
        id: trip.id,
        driver_id: currDriverId,
        driver_name: (seg && seg.driver_name) || trip.driver_name || "Non attribuito",
        origin: seg ? seg.origin : "",
        destination: seg ? seg.destination : "",
        start_odometer: seg ? Number(seg.start_odometer) : Number(trip.start_odometer),
      };
      this.stopForm = {
        trip_id: trip.id,
        current_odometer: seg ? seg.start_odometer : trip.start_odometer,
        next_destination: "",
        next_trip_type: seg ? seg.trip_type : "WORK",
        next_driver_id: currDriverId,
        next_passenger_ids: [],
        budget_id: seg && seg.budget_id ? String(seg.budget_id) : (this.activeBudgetId ? String(this.activeBudgetId) : ""),
        notes: "",
        photo: null,
        keep_convoy: Boolean(seg && seg.convoy_id),
        current_convoy_id: seg && seg.convoy_id ? seg.convoy_id : null,
        current_convoy_name: seg && seg.convoy_name ? seg.convoy_name : "",
      };
      this.modal = "stopTrip";
    },

    onStopDriverChange() {
      const drvId = Number(this.stopForm.next_driver_id);
      if (!drvId) return;
      this.stopForm.next_passenger_ids = (this.stopForm.next_passenger_ids || []).filter((id) => Number(id) !== drvId);
    },

    openStartConvoyModal() {
      const avail = this.availableVehicles();
      if (avail.length < 2) {
        this.toast("Servono almeno 2 veicoli disponibili per avviare un convoglio multi-auto.", "warning");
        return;
      }
      const cars = avail.slice(0, 2).map((v) => ({
        vehicle_id: String(v.id),
        driver_id: "",
        start_odometer: v.current_odometer,
        passenger_ids: [],
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : (v.budget_id ? String(v.budget_id) : ""),
      }));
      this.convoyStartForm = {
        name: "",
        trip_type: "PERSONAL",
        origin: "Sede",
        destination: "",
        notes: "",
        cars,
      };
      this.modal = "startConvoy";
    },

    addConvoyCarRow() {
      const avail = this.availableVehicles();
      const used = new Set((this.convoyStartForm.cars || []).map((c) => String(c.vehicle_id)));
      const nextVeh = avail.find((v) => !used.has(String(v.id)));
      if (!nextVeh) {
        this.toast("Non ci sono altri veicoli disponibili da aggiungere.", "warning");
        return;
      }
      this.convoyStartForm.cars.push({
        vehicle_id: String(nextVeh.id),
        driver_id: "",
        start_odometer: nextVeh.current_odometer,
        passenger_ids: [],
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : (nextVeh.budget_id ? String(nextVeh.budget_id) : ""),
      });
    },

    removeConvoyCarRow(idx) {
      if ((this.convoyStartForm.cars || []).length <= 2) return;
      this.convoyStartForm.cars.splice(idx, 1);
    },

    onConvoyCarVehicleChange(idx) {
      const row = this.convoyStartForm.cars[idx];
      if (!row) return;
      const v = this.availableVehicles().find((x) => String(x.id) === String(row.vehicle_id));
      if (v) row.start_odometer = v.current_odometer;
    },

    onConvoyCarDriverChange(idx) {
      const row = this.convoyStartForm.cars[idx];
      if (!row) return;
      const drvId = Number(row.driver_id);
      if (drvId) {
        row.passenger_ids = (row.passenger_ids || []).filter((id) => Number(id) !== drvId);
      }
    },

    convoyStartPreview() {
      const counts = {};
      const cars = this.convoyStartForm.cars || [];
      const seenVids = new Set();
      let dupVehicles = false;
      cars.forEach((c) => {
        if (c.vehicle_id) {
          if (seenVids.has(String(c.vehicle_id))) dupVehicles = true;
          seenVids.add(String(c.vehicle_id));
        }
        const ids = new Set();
        if (c.driver_id) ids.add(Number(c.driver_id));
        (c.passenger_ids || []).forEach((pid) => ids.add(Number(pid)));
        ids.forEach((uid) => {
          counts[uid] = (counts[uid] || 0) + 1;
        });
      });
      const uniqueIds = Object.keys(counts).map(Number);
      const dupUsers = uniqueIds.filter((uid) => counts[uid] > 1).map((uid) => this.userNameById(uid));
      return {
        totalPeople: uniqueIds.length,
        dupUsers,
        dupVehicles,
        shareLabel: uniqueIds.length >= 2 ? `1/${uniqueIds.length} a testa` : "-",
      };
    },

    toggleConvoyLinkMode() {
      this.convoyLinkMode = !this.convoyLinkMode;
      if (!this.convoyLinkMode) {
        this.selectedConvoySegmentIds = [];
      }
    },

    toggleConvoySegment(segId) {
      const n = Number(segId);
      const idx = this.selectedConvoySegmentIds.indexOf(n);
      if (idx >= 0) this.selectedConvoySegmentIds.splice(idx, 1);
      else this.selectedConvoySegmentIds.push(n);
    },

    openLinkConvoyModal() {
      const ids = [...this.selectedConvoySegmentIds];
      if (ids.length === 0) {
        this.toast("Seleziona almeno 2 tratte da unire in convoglio", "warning");
        return;
      }
      this.convoyLinkForm = {
        segment_ids: ids,
        convoy_id: "",
        name: "",
        notes: "",
      };
      this.modal = "linkConvoy";
    },

    openEndTripModal(trip) {
      const seg = trip.segments[trip.segments.length - 1];
      this.endTripTarget = {
        id: trip.id,
        vehicle_label: `${trip.vehicle_name} (${trip.vehicle_plate})`,
        start_odometer: Number(trip.start_odometer),
        seg_start_odometer: seg ? Number(seg.start_odometer) : Number(trip.start_odometer),
        route: seg ? `${seg.origin} → ${seg.destination}` : "",
      };
      this.endForm = {
        trip_id: trip.id,
        end_odometer: seg ? seg.start_odometer : trip.start_odometer,
        notes: "",
        report_issue: false,
        issue_category: "OTHER",
        issue_priority: "MEDIUM",
        issue_description: "",
        photo: null,
      };
      this.modal = "endTrip";
    },

    openRetroTripModal(vehicle = null) {
      const ab = this.activeBudget;
      const primaryId = ab ? (ab.vehicle_id || (Array.isArray(ab.vehicle_ids) && ab.vehicle_ids[0])) : null;
      const scoped = this.scopedVehiclesWithHistory().all;
      const groupVeh = primaryId ? scoped.find((x) => Number(x.id) === Number(primaryId)) : null;
      const v = vehicle || groupVeh || scoped[0];
      const baseKm = v ? v.current_odometer : 0;
      const nowStr = this.toLocalInputDT(new Date());
      this.retroForm = {
        vehicle_id: v ? String(v.id) : "",
        driver_id: "",
        _prev_driver_id: "",
        started_at: nowStr,
        ended_at: nowStr,
        notes: "",
        start_photo: null,
        end_photo: null,
        segments: [
          {
            driver_id: "",
            trip_type: "WORK",
            origin: "Sede",
            destination: "",
            start_odometer: baseKm,
            end_odometer: baseKm,
            passenger_ids: [],
            budget_id: this.activeBudgetId ? String(this.activeBudgetId) : (v && v.budget_id ? String(v.budget_id) : ""),
          },
        ],
      };
      this.modal = "retroTrip";
    },

    onRetroVehicleChange() {
      const v = this.vehicleByIdAny(this.retroForm.vehicle_id);
      if (v && this.retroForm.segments.length === 1) {
        this.retroForm.segments[0].start_odometer = v.current_odometer;
        this.retroForm.segments[0].end_odometer = v.current_odometer;
      }
    },

    onRetroDriverChange() {
      const nextStr = String(this.retroForm.driver_id || "");
      const prevStr = String(this.retroForm._prev_driver_id || "");
      this.retroForm.segments.forEach((seg) => {
        if (!seg.driver_id || String(seg.driver_id) === prevStr) {
          seg.driver_id = nextStr;
        }
        const effDrv = Number(seg.driver_id || nextStr);
        if (effDrv) {
          seg.passenger_ids = (seg.passenger_ids || []).filter((id) => Number(id) !== effDrv);
        }
      });
      this.retroForm._prev_driver_id = nextStr;
    },

    onRetroSegmentDriverChange(idx) {
      const seg = this.retroForm.segments[idx];
      if (!seg) return;
      if (idx === 0 && !this.retroForm.driver_id && seg.driver_id) {
        this.retroForm.driver_id = String(seg.driver_id);
        this.retroForm._prev_driver_id = String(seg.driver_id);
      }
      const effDrv = Number(seg.driver_id || this.retroForm.driver_id);
      if (effDrv) {
        seg.passenger_ids = (seg.passenger_ids || []).filter((id) => Number(id) !== effDrv);
      }
    },

    addRetroSegment() {
      const prev = this.retroForm.segments[this.retroForm.segments.length - 1];
      const nextStart = prev ? Number(prev.end_odometer || prev.start_odometer || 0) : 0;
      this.retroForm.segments.push({
        driver_id: (prev && prev.driver_id) ? String(prev.driver_id) : String(this.retroForm.driver_id || ""),
        trip_type: prev ? prev.trip_type : "WORK",
        origin: prev && prev.destination ? prev.destination : "Sede",
        destination: "",
        start_odometer: nextStart,
        end_odometer: nextStart,
        passenger_ids: [],
        budget_id: prev ? prev.budget_id : (this.activeBudgetId ? String(this.activeBudgetId) : ""),
      });
    },

    removeRetroSegment(idx) {
      if (this.retroForm.segments.length <= 1) return;
      this.retroForm.segments.splice(idx, 1);
    },

    async handleNamedPhotoSelect(event, targetObj, fieldName) {
      const file = event.target && event.target.files && event.target.files[0];
      if (!file) return;
      try {
        const compressed = await window.SCUMedia.compressImage(file);
        this.clearFormPhoto(targetObj, fieldName);
        targetObj[fieldName] = compressed;
        this.toast(`Foto ottimizzata: ${compressed.sizeKB} KB (${compressed.width}×${compressed.height}px)`, "info");
      } catch (err) {
        this.toast("Impossibile elaborare la foto: " + err.message, "danger");
      } finally {
        if (event && event.target) event.target.value = "";
      }
    },

    openCancelTripModal(trip) {
      this.cancelForm = { trip_id: trip.id, reason: "" };
      this.modal = "cancelTrip";
    },

    openEditTripModal(t) {
      const primaryDrv = t.driver_id ? String(t.driver_id) : "";
      this.editTripForm = {
        id: t.id,
        vehicle_id: t.vehicle_id,
        vehicle_label: `${t.vehicle_name} (${t.vehicle_plate})`,
        driver_id: primaryDrv,
        _prev_driver_id: primaryDrv,
        started_at: this.isoToLocalInputDT(t.started_at),
        ended_at: this.isoToLocalInputDT(t.ended_at || t.started_at),
        notes: t.notes || "",
        start_photo: null,
        end_photo: null,
        clear_start_photo: false,
        clear_end_photo: false,
        has_start_photo: Boolean(t.start_photo_id),
        has_end_photo: Boolean(t.end_photo_id),
        segments: (t.segments || []).map((s) => ({
          driver_id: s.driver_id ? String(s.driver_id) : primaryDrv,
          trip_type: s.trip_type === "UNATTRIBUTED" ? "WORK" : s.trip_type,
          origin: s.origin || "Sede",
          destination: s.destination || "",
          start_odometer: s.start_odometer,
          end_odometer: s.end_odometer ?? s.start_odometer,
          passenger_ids: s.passenger_ids ? [...s.passenger_ids] : [],
          budget_id: s.budget_id ? String(s.budget_id) : "",
          notes: s.notes || "",
        })),
      };
      this.modal = "editTrip";
    },

    addEditTripSegment() {
      const prev = this.editTripForm.segments[this.editTripForm.segments.length - 1];
      const nextStart = prev ? Number(prev.end_odometer || prev.start_odometer || 0) : 0;
      this.editTripForm.segments.push({
        driver_id: (prev && prev.driver_id) ? String(prev.driver_id) : String(this.editTripForm.driver_id || ""),
        trip_type: prev ? prev.trip_type : "WORK",
        origin: prev && prev.destination ? prev.destination : "Sede",
        destination: "",
        start_odometer: nextStart,
        end_odometer: nextStart,
        passenger_ids: [],
        budget_id: prev ? prev.budget_id : (this.activeBudgetId ? String(this.activeBudgetId) : ""),
        notes: "",
      });
    },

    removeEditTripSegment(idx) {
      if (this.editTripForm.segments.length <= 1) return;
      this.editTripForm.segments.splice(idx, 1);
    },

    onEditTripDriverChange() {
      const nextStr = String(this.editTripForm.driver_id || "");
      const prevStr = String(this.editTripForm._prev_driver_id || "");
      this.editTripForm.segments.forEach((seg) => {
        if (!seg.driver_id || String(seg.driver_id) === prevStr) {
          seg.driver_id = nextStr;
        }
        const effDrv = Number(seg.driver_id || nextStr);
        if (effDrv) {
          seg.passenger_ids = (seg.passenger_ids || []).filter((id) => Number(id) !== effDrv);
        }
      });
      this.editTripForm._prev_driver_id = nextStr;
    },

    onEditSegmentDriverChange(idx) {
      const seg = this.editTripForm.segments[idx];
      if (!seg) return;
      const effDrv = Number(seg.driver_id || this.editTripForm.driver_id);
      if (effDrv) {
        seg.passenger_ids = (seg.passenger_ids || []).filter((id) => Number(id) !== effDrv);
      }
    },

    applyEditDriverToAllSegments() {
      const drvStr = String(this.editTripForm.driver_id || "");
      if (!drvStr) return;
      const drvId = Number(drvStr);
      this.editTripForm.segments.forEach((seg) => {
        seg.driver_id = drvStr;
        seg.passenger_ids = (seg.passenger_ids || []).filter((id) => Number(id) !== drvId);
      });
      this.editTripForm._prev_driver_id = drvStr;
    },

    onRefuelVehicleChange() {
      const v = this.vehicleByIdAny(this.refuelForm.vehicle_id);
      if (v) {
        this.refuelForm.odometer = v.current_odometer;
      }
    },

    refuelPricePerLiter() {
      const amt = Number(this.refuelForm.amount);
      const lit = Number(this.refuelForm.liters);
      if (!amt || !lit || amt <= 0 || lit <= 0) return null;
      const unit = amt / lit;
      if (this.refuelForm.currency === "ZAR") {
        const eurUnit = unit / this.effectiveRate(this.refuelForm.exchange_rate_zar_per_eur);
        return `R ${unit.toFixed(3)}/L (${eurUnit.toFixed(3)} €/L)`;
      }
      return `${unit.toFixed(3)} €/L`;
    },

    openForceCloseModal(trip) {
      const seg = trip.segments[trip.segments.length - 1];
      this.forceCloseForm = {
        trip_id: trip.id,
        end_odometer: seg ? seg.start_odometer : trip.start_odometer,
        reason: "",
      };
      this.modal = "forceCloseTrip";
    },

    openRefuelModal(vehicle = null) {
      const ab = this.activeBudget;
      const primaryId = ab ? (ab.vehicle_id || (Array.isArray(ab.vehicle_ids) && ab.vehicle_ids[0])) : null;
      const scoped = this.scopedVehiclesWithHistory().all;
      const groupVeh = primaryId ? scoped.find((x) => Number(x.id) === Number(primaryId)) : null;
      const v = vehicle || groupVeh || scoped[0];
      this.refuelForm = {
        vehicle_id: v ? String(v.id) : "",
        payer_id: this.user.id ? String(this.user.id) : "",
        odometer: v ? v.current_odometer : 0,
        refuel_date: this.toLocalInputDT(new Date()),
        amount: "",
        currency: this.inputCurrency || "EUR",
        exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
        liters: "",
        refuel_type: "FULL",
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : (v && v.budget_id ? String(v.budget_id) : ""),
        notes: "",
        photo: null,
      };
      this.modal = "refuel";
    },

    openBudgetModal(b = null) {
      if (this.allVehicles.length === 0 && this.online) {
        this.loadAllVehicles();
      }
      const nextName = this.nextGroupDefaultName();
      const initialVehIds = b
        ? (Array.isArray(b.vehicle_ids) && b.vehicle_ids.length > 0
            ? b.vehicle_ids.map(Number)
            : (b.vehicle_id ? [Number(b.vehicle_id)] : []))
        : [];
      this.budgetForm = b
        ? {
            id: b.id,
            original_name: b.name,
            name: b.name,
            category: b.category,
            group_name: b.group_name || b.name,
            allocated_amount: b.allocated_amount_eur,
            currency: "EUR",
            exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
            vehicle_id: b.vehicle_id ? String(b.vehicle_id) : "",
            vehicle_ids: initialVehIds,
            period_start: b.period_start || "",
            period_end: b.period_end || "",
            alert_threshold_pct: b.alert_threshold_pct,
            auto_track_work_costs: Boolean(b.auto_track_work_costs),
            auto_track_members_personal: Boolean(b.auto_track_members_personal),
            member_ids: b.member_ids ? [...b.member_ids] : [],
            notes: b.notes || "",
          }
        : {
            id: null,
            original_name: "",
            name: nextName,
            category: "PERSONAL_POOL",
            group_name: nextName,
            allocated_amount: "0.00",
            currency: this.inputCurrency || "EUR",
            exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
            vehicle_id: "",
            vehicle_ids: [],
            period_start: "",
            period_end: "",
            alert_threshold_pct: 80,
            auto_track_work_costs: false,
            auto_track_members_personal: false,
            member_ids: [],
            notes: "",
          };
      this.modal = "budget";
    },

    filteredBudgets() {
      if (!this.budgetGroupFilter) return this.budgets;
      if (this.budgetGroupFilter === "__NONE__") return this.budgets.filter((b) => !b.group_name);
      return this.budgets.filter((b) => b.group_name === this.budgetGroupFilter);
    },

    budgetGroupsList() {
      const s = new Set();
      this.budgets.forEach((b) => {
        if (b.group_name) s.add(b.group_name);
      });
      return Array.from(s).sort();
    },

    openBudgetTxModal(b) {
      this.budgetTxForm = {
        budget_id: b.id,
        budget_name: b.name,
        tx_type: "EXPENSE",
        amount: "",
        currency: this.inputCurrency || "EUR",
        exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
        description: "",
        vehicle_id: b.vehicle_id ? String(b.vehicle_id) : "",
      };
      this.modal = "budgetTx";
    },

    openRectifyModal(refuel) {
      const origCurr = refuel.original_currency === "ZAR" ? "ZAR" : "EUR";
      this.rectifyForm = {
        refuel_id: refuel.id,
        void_only: false,
        reason: "",
        new_odometer: refuel.odometer,
        new_amount: origCurr === "ZAR" ? (refuel.original_amount || refuel.amount_eur) : refuel.amount_eur,
        new_currency: origCurr,
        new_exchange_rate_zar_per_eur: String(refuel.exchange_rate_zar_per_eur || this.zarPerEur || 20),
        new_liters: refuel.liters,
        new_refuel_type: refuel.refuel_type,
      };
      this.modal = "rectifyRefuel";
    },

    openIssueModal(vehicle = null) {
      const ordered = this.orderedDashboardVehicles();
      const v = vehicle || ordered[0];
      this.issueForm = {
        vehicle_id: v ? String(v.id) : "",
        category: "MECHANICAL",
        priority: "MEDIUM",
        description: "",
        photo: null,
      };
      this.modal = "issue";
    },

    openIssueEditModal(issue) {
      this.issueEditForm = {
        id: issue.id,
        status: issue.status,
        priority: issue.priority,
        admin_notes: issue.admin_notes || "",
      };
      this.modal = "issueEdit";
    },

    openSettlementModal(preset = null) {
      const other = this.activeUsers.find((u) => u.id !== this.user.id);
      const curr = this.inputCurrency || "EUR";
      let amt = "";
      if (preset && preset.amount_eur) {
        const numEur = Number(preset.amount_eur);
        amt = curr === "ZAR" ? this.eurToZar(numEur).toFixed(2) : numEur.toFixed(2);
      }
      const workPart = preset ? Number(preset.work_amount_eur || 0) : 0;
      const persPart = preset ? Number(preset.personal_amount_eur || 0) : 0;
      const defaultNotes =
        workPart > 0
          ? `Include ${this.fmtEurOnly(workPart)} lavoro/ente (${this.fmtEurOnly(persPart)} svago) — in attesa rimborso ente`
          : "";
      this.settlementForm = {
        from_user_id: preset && preset.from_user_id ? String(preset.from_user_id) : (this.user.id ? String(this.user.id) : ""),
        to_user_id: preset && preset.to_user_id ? String(preset.to_user_id) : (other ? String(other.id) : ""),
        amount: amt,
        currency: curr,
        exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
        payment_method: "Bonifico / Contanti",
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : "",
        notes: defaultNotes,
      };
      this.modal = "settlement";
    },

    openCancelSettlementModal(s) {
      this.cancelSettlementForm = {
        settlement_id: s.id,
        label: `${s.from_user_name} → ${s.to_user_name} (${this.fmtEur(s.amount_eur)})`,
        reason: "",
      };
      this.modal = "cancelSettlement";
    },

    openAdjustmentModal(kind) {
      const firstUser = this.activeUsers[0];
      this.adjustmentForm = {
        kind,
        user_id: firstUser ? String(firstUser.id) : "",
        amount: "",
        currency: this.inputCurrency || "EUR",
        exchange_rate_zar_per_eur: String(this.zarPerEur || 20),
        budget_id: this.activeBudgetId ? String(this.activeBudgetId) : "",
        description: kind === "reimbursement" ? "Rimborso spese carburante" : "Versamento cassa comune",
      };
      this.modal = "adjustment";
    },

    openUserModal(u = null) {
      this.userForm = u
        ? {
            id: u.id,
            full_name: u.full_name,
            email: u.email || "",
            role: u.role,
            budget_ids: Array.isArray(u.budget_ids) ? u.budget_ids.map(Number) : [],
          }
        : {
            id: null,
            full_name: "",
            email: "",
            role: "volunteer",
            budget_ids: [],
          };
      this.modal = "user";
    },

    openVehicleModal(v = null) {
      this.vehicleForm = v
        ? {
            id: v.id,
            name: v.name,
            make: v.make,
            model: v.model,
            plate: v.plate,
            current_odometer: v.current_odometer,
            status: v.status,
            insurance_expiry: v.insurance_expiry || "",
            inspection_expiry: v.inspection_expiry || "",
            rental_start_date: v.rental_start_date || "",
            rental_end_date: v.rental_end_date || "",
            rental_daily_km_limit: v.rental_daily_km_limit !== null && v.rental_daily_km_limit !== undefined ? String(v.rental_daily_km_limit) : "",
            rental_start_odometer: v.rental_start_odometer !== null && v.rental_start_odometer !== undefined ? String(v.rental_start_odometer) : "",
            replaces_vehicle_id: v.replaces_vehicle_id ? String(v.replaces_vehicle_id) : "",
            rental_rollover_km_override: v.rental_rollover_km_override !== null && v.rental_rollover_km_override !== undefined ? String(v.rental_rollover_km_override) : "",
            budget_id: v.budget_id ? String(v.budget_id) : "",
            notes: v.notes || "",
          }
        : {
            id: null,
            name: "",
            make: "",
            model: "",
            plate: "",
            current_odometer: 0,
            status: "AVAILABLE",
            insurance_expiry: "",
            inspection_expiry: "",
            rental_start_date: "",
            rental_end_date: "",
            rental_daily_km_limit: "",
            rental_start_odometer: "",
            replaces_vehicle_id: "",
            rental_rollover_km_override: "",
            budget_id: this.activeBudgetId ? String(this.activeBudgetId) : "",
            notes: "",
          };
      this.modal = "vehicle";
    },

    openReplaceVehicleModal(v) {
      const todayIso = new Date().toISOString().slice(0, 10);
      const rk = v.rental_km || null;
      const chain = rk && Array.isArray(rk.chain) ? rk.chain : [];
      const prevNode = chain.length >= 2 ? chain[chain.length - 2] : null;
      const sameDayPrev = Boolean(
        prevNode && prevNode.rental_end_date && v.rental_start_date && prevNode.rental_end_date === v.rental_start_date
      );
      const otherActive = (this.allVehicles || []).filter((x) => x.is_active && Number(x.id) !== Number(v.id));
      this.replaceForm = {
        old_vehicle_id: v.id,
        old_vehicle_name: v.name,
        old_vehicle_plate: v.plate,
        old_current_odometer: v.current_odometer,
        old_rental_start_date: v.rental_start_date || "",
        old_rental_daily_km_limit: v.rental_daily_km_limit || null,
        old_rental_start_odometer: rk ? rk.start_odometer : (v.rental_start_odometer !== null && v.rental_start_odometer !== undefined ? v.rental_start_odometer : v.current_odometer),
        old_rental_rollover_km: rk ? Number(rk.rollover_km || 0) : 0,
        old_same_day_swap: sameDayPrev,
        old_has_open_fuel_cycle: Boolean(v.has_open_fuel_cycle),
        old_open_cycle_km: v.open_cycle_km,
        swap_date: todayIso,
        old_final_odometer: v.current_odometer,
        archive_old_vehicle: true,
        mode: "create",
        new_name: "",
        new_make: "",
        new_model: "",
        new_plate: "",
        new_start_odometer: 0,
        new_daily_km_limit: v.rental_daily_km_limit ? String(v.rental_daily_km_limit) : "",
        new_insurance_expiry: "",
        new_inspection_expiry: "",
        new_budget_id: v.budget_id ? String(v.budget_id) : "",
        new_notes: "",
        target_vehicle_id: otherActive.length ? String(otherActive[0].id) : "",
        rollover_km_override: "",
        notes: "",
      };
      this.modal = "replaceVehicle";
    },

    replaceRolloverPreview() {
      const f = this.replaceForm;
      if (!f || !f.old_rental_start_date || !f.old_rental_daily_km_limit) {
        return { hasContract: false, rollover: 0, days: 0, ownAllowed: 0, driven: 0 };
      }
      const swapStr = f.swap_date || new Date().toISOString().slice(0, 10);
      const startDt = new Date(f.old_rental_start_date + "T00:00:00");
      const swapDt = new Date(swapStr + "T00:00:00");
      const diffDays = Math.round((swapDt - startDt) / 86400000);
      let days = 0;
      if (diffDays >= 0) {
        days = f.old_same_day_swap ? Math.max(0, diffDays) : (diffDays + 1);
      }
      const ownAllowed = days * Number(f.old_rental_daily_km_limit);
      const allowed = ownAllowed + Number(f.old_rental_rollover_km || 0);
      const finalOdo = Number(f.old_final_odometer || f.old_current_odometer || 0);
      const driven = Math.max(0, finalOdo - Number(f.old_rental_start_odometer || 0));
      return {
        hasContract: true,
        days,
        ownAllowed,
        allowed,
        driven,
        rollover: allowed - driven,
      };
    },

    async openVehicleDetail(vehicleId) {
      try {
        this.selectedVehicleDetail = await this.fetchWithCache(`vehicle_${vehicleId}`, `/api/vehicles/${vehicleId}`);
        this.modal = "vehicleDetail";
      } catch (err) {
        this.toast(err.message, "danger");
      }
    },

    openVehicleDocModal(vehicleId) {
      this.vehicleDocForm = { vehicle_id: vehicleId, title: "", doc_type: "ASSICURAZIONE", expiry_date: "", notes: "", file: null };
      this.modal = "vehicleDoc";
    },

    openReconstructModal(anom) {
      const first = this.activeUsers[0];
      this.reconstructForm = {
        anomaly_id: anom.id,
        driver_id: first ? String(first.id) : "",
        trip_type: "WORK",
        destination: "Ricostruzione amministrativa",
        passenger_ids: [],
        resolution_notes: "",
        dismiss: false,
      };
      this.modal = "reconstruct";
    },

    async viewPhoto(mediaId, fallbackTitle = "") {
      this.photoModalError = "";
      this.photoModalUrl = this.photoSrc(mediaId);
      let found = this.mediaItems.find((m) => Number(m.id) === Number(mediaId)) || null;
      if (!found && this.online) {
        await this.loadMedia();
        found = this.mediaItems.find((m) => Number(m.id) === Number(mediaId)) || null;
      }
      this.photoModalMeta = found || (fallbackTitle ? { id: mediaId, is_image: true, context_title: fallbackTitle, category_label: "Foto", context_detail: "", uploaded_by_name: "-", review_status: "PENDING" } : null);
      this.photoReviewNotes = found?.review_notes || "";
      this.modal = "photo";
    },

    openMediaModal(item, focusNotes = false) {
      this.photoModalError = "";
      this.photoModalUrl = this.photoSrc(item.id, item.url);
      this.photoModalMeta = { ...item };
      this.photoReviewNotes = item.review_notes || "";
      this.photoFocusNotes = focusNotes;
      this.modal = "photo";
      if (focusNotes) {
        this.$nextTick(() => {
          const inp = document.getElementById("photo-review-notes-input");
          if (inp) inp.focus();
        });
      }
    },

    photoIndex() {
      if (!this.photoModalMeta || !this.mediaItems.length) return -1;
      return this.mediaItems.findIndex((m) => Number(m.id) === Number(this.photoModalMeta.id));
    },

    stepPhoto(delta) {
      const idx = this.photoIndex();
      if (idx < 0 || this.mediaItems.length < 2) return;
      const nextIdx = (idx + delta + this.mediaItems.length) % this.mediaItems.length;
      this.openMediaModal(this.mediaItems[nextIdx], false);
    },

    async resetMediaFilters() {
      this.mediaFilters = { review_status: "", entity_type: "", vehicle_id: "", include_chain: true, uploaded_by_id: "" };
      await this.loadMedia();
    },

    async resetTripFilters() {
      this.tripFilters = { vehicle_id: "", include_chain: true, status: "", trip_type: "", driver_id: "", date_from: "", date_to: "", search: "" };
      await this.loadTrips();
    },

    async resetRefuelFilters() {
      this.refuelFilters = { vehicle_id: "", include_chain: true };
      await this.loadRefuels();
    },

    async resetIssueFilters() {
      this.issueFilters = { vehicle_id: "", status: "" };
      await this.loadIssues();
    },

    resetLedgerFilters() {
      this.ledgerFilters = { user_id: "", entry_type: "", search: "" };
    },

    photoSrc(mediaId, fallbackUrl = null) {
      if (this.photoBlobCache[mediaId]) return this.photoBlobCache[mediaId];
      return fallbackUrl || `/api/media/${mediaId}`;
    },

    async handlePhotoImgError(event, mediaId, isModal = false) {
      const img = event?.target;
      if (!img || img.dataset.retried === "1") {
        this.photoFailedIds = { ...this.photoFailedIds, [mediaId]: true };
        if (isModal) this.photoModalError = "Impossibile caricare l'immagine dal server (file mancante o sessione scaduta).";
        return;
      }
      img.dataset.retried = "1";
      try {
        const resp = await fetch(`/api/media/${mediaId}`, { credentials: "same-origin" });
        if (!resp.ok) {
          this.photoFailedIds = { ...this.photoFailedIds, [mediaId]: true };
          if (isModal) this.photoModalError = `Errore caricamento foto (HTTP ${resp.status}).`;
          return;
        }
        const blob = await resp.blob();
        const objUrl = URL.createObjectURL(blob);
        this.photoBlobCache = { ...this.photoBlobCache, [mediaId]: objUrl };
        img.src = objUrl;
        if (isModal) {
          this.photoModalUrl = objUrl;
          this.photoModalError = "";
        }
      } catch (_) {
        this.photoFailedIds = { ...this.photoFailedIds, [mediaId]: true };
        if (isModal) this.photoModalError = "Errore di rete durante il caricamento della foto.";
      }
    },

    async reviewMedia(mediaId, reviewStatus, notes = null) {
      this.submitting = true;
      try {
        const updated = await window.SCUApi.request("PATCH", `/api/media/${mediaId}/review`, {
          review_status: reviewStatus,
          review_notes: notes || null,
        });
        if (this.photoModalMeta && Number(this.photoModalMeta.id) === Number(mediaId)) {
          this.photoModalMeta = updated;
          this.photoReviewNotes = updated.review_notes || "";
        }
        await this.loadMedia();
        const label = this.statusBadge(reviewStatus).label;
        this.toast(`Foto aggiornata: ${label}`, "success");
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async deleteMedia(m) {
      if (this.busyActionKey) return;
      const title = m.context_title || `#${m.id}`;
      const ok = await this.openConfirm({
        title: "Elimina foto",
        message: `Eliminare definitivamente "${title}" anche dal disco? Verrà scollegata dal viaggio o rifornimento associato.`,
        confirmLabel: "Elimina foto",
      });
      if (!ok) return;
      this.busyActionKey = `media:${m.id}`;
      try {
        await window.SCUApi.request("DELETE", `/api/media/${m.id}`);
        if (this.modal === "photo" && this.photoModalMeta && Number(this.photoModalMeta.id) === Number(m.id)) {
          this.modal = null;
        }
        this.toast("Foto eliminata definitivamente", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    // --- Azioni ---
    async changeTripDriver(trip, newDriverId) {
      if (this.busyActionKey || !newDriverId) return;
      const nextId = Number(newDriverId);
      if (trip.driver_id && Number(trip.driver_id) === nextId) return;
      this.busyActionKey = `tripDriver:${trip.id}`;
      try {
        await window.SCUApi.request("PATCH", `/api/trips/${trip.id}/driver`, { driver_id: nextId });
        this.toast(`Guidatore aggiornato: ${this.userNameById(nextId)}`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async changeSegmentDriver(trip, seg, newDriverId) {
      if (this.busyActionKey || !newDriverId || !seg) return;
      const nextId = Number(newDriverId);
      if (seg.driver_id && Number(seg.driver_id) === nextId) return;
      this.busyActionKey = `segDriver:${seg.id}`;
      try {
        await window.SCUApi.request("PATCH", `/api/trips/${trip.id}/segments/${seg.id}/driver`, { driver_id: nextId });
        this.toast(`Guidatore segmento #${seg.segment_index} aggiornato: ${this.userNameById(nextId)}`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitStartTrip() {
      if (!this.startForm.driver_id) {
        this.toast("Seleziona chi guida prima di avviare il viaggio", "warning");
        return;
      }
      this.submitting = true;
      try {
        const payload = {
          vehicle_id: Number(this.startForm.vehicle_id),
          driver_id: Number(this.startForm.driver_id),
          start_odometer: Number(this.startForm.start_odometer),
          trip_type: this.startForm.trip_type,
          origin: this.startForm.origin || "Sede",
          destination: this.startForm.destination,
          passenger_ids: this.startForm.passenger_ids,
          budget_id: this.startForm.budget_id ? Number(this.startForm.budget_id) : null,
          notes: this.startForm.notes || null,
          convoy_id: (this.startForm.convoy_mode === "join" && this.startForm.convoy_id)
            ? Number(this.startForm.convoy_id)
            : null,
          create_convoy: this.startForm.convoy_mode === "new",
          convoy_name: (this.startForm.convoy_mode === "new" && this.startForm.convoy_name)
            ? this.startForm.convoy_name
            : null,
        };
        if (!this.online) {
          await window.SCUSync.enqueue({
            label: `Richiesta avvio viaggio (${payload.destination}) — da confermare su server`,
            method: "POST",
            path: "/api/trips/start",
            payload,
            photoBlob: this.startForm.photo?.blob || null,
            photoFilename: this.startForm.photo?.filename || null,
            photoField: "start_photo_id",
            photoEntityType: "trip_start",
          });
          await this.refreshOutbox();
          this.modal = null;
          this.toast("Salvato sul dispositivo (in attesa conferma server al ritorno della connessione)", "warning");
          return;
        }
        if (this.startForm.photo) {
          const media = await window.SCUMedia.uploadCompressed(this.startForm.photo.blob, this.startForm.photo.filename, "trip_start");
          payload.start_photo_id = media.id;
        }
        const res = await window.SCUApi.request("POST", "/api/trips/start", payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        if (res.anomaly) {
          this.toast(`Viaggio avviato con anomalia km (+${res.anomaly.gap_km} km segnalati agli admin)`, "warning");
        } else {
          this.toast("Viaggio avviato", "success");
        }
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitStopTrip() {
      this.submitting = true;
      try {
        const payload = {
          current_odometer: Number(this.stopForm.current_odometer),
          next_destination: this.stopForm.next_destination,
          next_trip_type: this.stopForm.next_trip_type,
          next_driver_id: this.stopForm.next_driver_id ? Number(this.stopForm.next_driver_id) : null,
          next_passenger_ids: this.stopForm.next_passenger_ids,
          budget_id: this.stopForm.budget_id ? Number(this.stopForm.budget_id) : null,
          notes: this.stopForm.notes || null,
          convoy_id: (this.stopForm.keep_convoy && this.stopForm.current_convoy_id)
            ? Number(this.stopForm.current_convoy_id)
            : null,
        };
        if (this.stopForm.photo) {
          const media = await window.SCUMedia.uploadCompressed(this.stopForm.photo.blob, this.stopForm.photo.filename, "trip_stop");
          payload.photo_id = media.id;
        }
        await window.SCUApi.request("POST", `/api/trips/${this.stopForm.trip_id}/stop`, payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        this.toast("Tappa registrata e nuovo segmento avviato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitStartConvoy() {
      const cars = this.convoyStartForm.cars || [];
      if (cars.length < 2) {
        this.toast("Servono almeno 2 auto per il convoglio", "warning");
        return;
      }
      if (cars.some((c) => !c.vehicle_id || !c.driver_id)) {
        this.toast("Seleziona veicolo e guidatore per tutte le auto del convoglio", "warning");
        return;
      }
      const prev = this.convoyStartPreview();
      if (prev.dupVehicles) {
        this.toast("Non puoi selezionare la stessa auto due volte", "warning");
        return;
      }
      if (prev.dupUsers.length > 0) {
        this.toast(`${prev.dupUsers.join(", ")} non può essere su due auto contemporaneamente`, "warning");
        return;
      }
      this.submitting = true;
      try {
        const payload = {
          name: this.convoyStartForm.name || null,
          trip_type: this.convoyStartForm.trip_type || "PERSONAL",
          origin: this.convoyStartForm.origin || "Sede",
          destination: this.convoyStartForm.destination,
          notes: this.convoyStartForm.notes || null,
          cars: cars.map((c) => ({
            vehicle_id: Number(c.vehicle_id),
            driver_id: Number(c.driver_id),
            start_odometer: Number(c.start_odometer),
            passenger_ids: c.passenger_ids || [],
            budget_id: c.budget_id ? Number(c.budget_id) : null,
          })),
        };
        const res = await window.SCUApi.request("POST", "/api/convoys/start", payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        const anoms = (res.anomalies || []).length;
        this.toast(
          anoms > 0
            ? `Convoglio avviato (${res.trips.length} auto, ${anoms} anomalie km segnalate)`
            : `Convoglio "${res.convoy.name}" avviato con ${res.trips.length} auto`,
          anoms > 0 ? "warning" : "success"
        );
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitLinkConvoy() {
      this.submitting = true;
      try {
        const payload = {
          segment_ids: this.convoyLinkForm.segment_ids.map(Number),
          convoy_id: this.convoyLinkForm.convoy_id ? Number(this.convoyLinkForm.convoy_id) : null,
          name: this.convoyLinkForm.name || null,
          notes: this.convoyLinkForm.notes || null,
        };
        const res = await window.SCUApi.request("POST", "/api/convoys/link", payload);
        this.modal = null;
        this.convoyLinkMode = false;
        this.selectedConvoySegmentIds = [];
        this.toast(`Convoglio "${res.convoy.name}" aggiornato (${res.convoy.participants_count} partecipanti)`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async unlinkSegmentFromConvoy(convoyId, segmentId) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: "Scollega dal convoglio",
        message: "Scollegare questa tratta dal convoglio? I costi e i cicli carburante verranno ricalcolati automaticamente.",
        confirmLabel: "Scollega",
      });
      if (!ok) return;
      this.busyActionKey = `unlinkConvoy:${segmentId}`;
      try {
        await window.SCUApi.request("DELETE", `/api/convoys/${convoyId}/segments/${segmentId}`);
        this.toast("Tratta scollegata dal convoglio", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitEndTrip() {
      this.submitting = true;
      try {
        const payload = {
          end_odometer: Number(this.endForm.end_odometer),
          notes: this.endForm.notes || null,
          issue_category: this.endForm.report_issue ? this.endForm.issue_category : null,
          issue_priority: this.endForm.issue_priority,
          issue_description: this.endForm.report_issue ? this.endForm.issue_description : null,
        };
        if (!this.online) {
          await window.SCUSync.enqueue({
            label: `Chiusura viaggio #${this.endForm.trip_id}`,
            method: "POST",
            path: `/api/trips/${this.endForm.trip_id}/end`,
            payload,
            photoBlob: this.endForm.photo?.blob || null,
            photoFilename: this.endForm.photo?.filename || null,
            photoField: "end_photo_id",
            photoEntityType: "trip_end",
          });
          await this.refreshOutbox();
          this.modal = null;
          this.toast("Chiusura salvata sul dispositivo (verrà sincronizzata appena online)", "warning");
          return;
        }
        if (this.endForm.photo) {
          const media = await window.SCUMedia.uploadCompressed(this.endForm.photo.blob, this.endForm.photo.filename, "trip_end");
          payload.end_photo_id = media.id;
        }
        await window.SCUApi.request("POST", `/api/trips/${this.endForm.trip_id}/end`, payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        this.toast("Viaggio terminato e veicolo reso disponibile", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitRetroTrip() {
      if (!this.retroForm.driver_id) {
        this.toast("Seleziona il guidatore del viaggio", "warning");
        return;
      }
      this.submitting = true;
      try {
        const payload = {
          vehicle_id: Number(this.retroForm.vehicle_id),
          driver_id: Number(this.retroForm.driver_id),
          started_at: this.retroForm.started_at ? new Date(this.retroForm.started_at).toISOString() : null,
          ended_at: this.retroForm.ended_at ? new Date(this.retroForm.ended_at).toISOString() : null,
          notes: this.retroForm.notes || null,
          segments: this.retroForm.segments.map((s) => ({
            driver_id: s.driver_id ? Number(s.driver_id) : Number(this.retroForm.driver_id),
            trip_type: s.trip_type,
            origin: s.origin || "Sede",
            destination: s.destination,
            start_odometer: Number(s.start_odometer),
            end_odometer: Number(s.end_odometer),
            passenger_ids: s.passenger_ids,
            budget_id: s.budget_id ? Number(s.budget_id) : null,
          })),
        };
        if (!this.online) {
          await window.SCUSync.enqueue({
            label: `Viaggio a posteriori (${payload.segments[0]?.destination || ""})`,
            method: "POST",
            path: "/api/trips/retroactive",
            payload,
            photoBlob: this.retroForm.end_photo?.blob || null,
            photoFilename: this.retroForm.end_photo?.filename || null,
            photoField: "end_photo_id",
            photoEntityType: "trip_end",
          });
          await this.refreshOutbox();
          this.modal = null;
          this.toast("Viaggio a posteriori salvato sul dispositivo", "warning");
          return;
        }
        if (this.retroForm.start_photo) {
          const m1 = await window.SCUMedia.uploadCompressed(this.retroForm.start_photo.blob, this.retroForm.start_photo.filename, "trip_start");
          payload.start_photo_id = m1.id;
        }
        if (this.retroForm.end_photo) {
          const m2 = await window.SCUMedia.uploadCompressed(this.retroForm.end_photo.blob, this.retroForm.end_photo.filename, "trip_end");
          payload.end_photo_id = m2.id;
        }
        const res = await window.SCUApi.request("POST", "/api/trips/retroactive", payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        if (res.anomaly) {
          this.toast(`Viaggio a posteriori salvato con discrepanza km (+${res.anomaly.gap_km} km)`, "warning");
        } else {
          this.toast("Viaggio a posteriori registrato", "success");
        }
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitCancelTrip() {
      this.submitting = true;
      try {
        await window.SCUApi.request("POST", `/api/trips/${this.cancelForm.trip_id}/cancel`, { reason: this.cancelForm.reason });
        this.modal = null;
        this.toast("Viaggio annullato e movimenti stornati", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitEditTrip() {
      this.submitting = true;
      try {
        const payload = {
          driver_id: this.editTripForm.driver_id ? Number(this.editTripForm.driver_id) : null,
          started_at: this.editTripForm.started_at ? new Date(this.editTripForm.started_at).toISOString() : null,
          ended_at: this.editTripForm.ended_at ? new Date(this.editTripForm.ended_at).toISOString() : null,
          notes: this.editTripForm.notes,
          clear_start_photo: Boolean(this.editTripForm.clear_start_photo),
          clear_end_photo: Boolean(this.editTripForm.clear_end_photo),
          segments: this.editTripForm.segments.map((s) => ({
            driver_id: s.driver_id ? Number(s.driver_id) : (this.editTripForm.driver_id ? Number(this.editTripForm.driver_id) : null),
            trip_type: s.trip_type,
            origin: s.origin || "Sede",
            destination: s.destination,
            start_odometer: Number(s.start_odometer),
            end_odometer: Number(s.end_odometer),
            passenger_ids: s.passenger_ids,
            budget_id: s.budget_id ? Number(s.budget_id) : null,
            notes: s.notes || null,
          })),
        };
        if (this.editTripForm.start_photo) {
          const m1 = await window.SCUMedia.uploadCompressed(this.editTripForm.start_photo.blob, this.editTripForm.start_photo.filename, "trip_start");
          payload.start_photo_id = m1.id;
          payload.clear_start_photo = false;
        }
        if (this.editTripForm.end_photo) {
          const m2 = await window.SCUMedia.uploadCompressed(this.editTripForm.end_photo.blob, this.editTripForm.end_photo.filename, "trip_end");
          payload.end_photo_id = m2.id;
          payload.clear_end_photo = false;
        }
        await window.SCUApi.request("PATCH", `/api/trips/${this.editTripForm.id}`, payload);
        this.modal = null;
        this.toast("Viaggio aggiornato e contabilità ricalcolata", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async deleteTrip(t) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: `Elimina Viaggio #${t.id}`,
        message: `Eliminare definitivamente il viaggio (${t.start_odometer} → ${t.end_odometer ?? "..."} km)? I movimenti contabili collegati verranno stornati e i chilometri del veicolo ricalcolati.`,
        confirmLabel: "Elimina viaggio",
      });
      if (!ok) return;
      this.busyActionKey = `trip:${t.id}`;
      try {
        await window.SCUApi.request("DELETE", `/api/trips/${t.id}`);
        this.toast(`Viaggio #${t.id} eliminato`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async deleteRefuel(r) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: `Elimina Rifornimento #${r.id}`,
        message: `Eliminare il rifornimento (${this.fmtEur(r.amount_eur)} a ${r.odometer} km)? I cicli carburante e i saldi verranno ricalcolati.`,
        confirmLabel: "Elimina rifornimento",
      });
      if (!ok) return;
      this.busyActionKey = `refuel:${r.id}`;
      try {
        await window.SCUApi.request("DELETE", `/api/refuels/${r.id}`);
        this.toast(`Rifornimento #${r.id} eliminato`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async deleteIssue(iss) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: `Elimina Segnalazione #${iss.id}`,
        message: "Eliminare definitivamente questa segnalazione dal registro?",
        confirmLabel: "Elimina",
      });
      if (!ok) return;
      this.busyActionKey = `issue:${iss.id}`;
      try {
        await window.SCUApi.request("DELETE", `/api/issues/${iss.id}`);
        this.toast("Segnalazione eliminata", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitForceCloseTrip() {
      this.submitting = true;
      try {
        await window.SCUApi.request("POST", `/api/trips/${this.forceCloseForm.trip_id}/force-close`, {
          end_odometer: Number(this.forceCloseForm.end_odometer),
          reason: this.forceCloseForm.reason,
        });
        this.modal = null;
        this.toast("Viaggio chiuso d'ufficio e registrato in audit", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitRefuel() {
      this.submitting = true;
      try {
        const curr = this.refuelForm.currency || "EUR";
        const payload = {
          vehicle_id: Number(this.refuelForm.vehicle_id),
          payer_id: this.isAdmin ? Number(this.refuelForm.payer_id) : null,
          odometer: Number(this.refuelForm.odometer),
          refuel_date: this.refuelForm.refuel_date ? new Date(this.refuelForm.refuel_date).toISOString() : null,
          amount: String(this.refuelForm.amount),
          currency: curr,
          exchange_rate_zar_per_eur: curr === "ZAR" ? String(this.refuelForm.exchange_rate_zar_per_eur || this.zarPerEur || 20) : null,
          liters: String(this.refuelForm.liters),
          refuel_type: this.refuelForm.refuel_type,
          budget_id: this.refuelForm.budget_id ? Number(this.refuelForm.budget_id) : null,
          notes: this.refuelForm.notes || null,
        };
        if (!this.online) {
          const unitLabel = curr === "ZAR" ? `R ${payload.amount}` : `${payload.amount} €`;
          await window.SCUSync.enqueue({
            label: `Rifornimento ${unitLabel} (${payload.odometer} km)`,
            method: "POST",
            path: "/api/refuels",
            payload,
            photoBlob: this.refuelForm.photo?.blob || null,
            photoFilename: this.refuelForm.photo?.filename || null,
            photoField: "receipt_photo_id",
            photoEntityType: "refuel_receipt",
          });
          await this.refreshOutbox();
          this.modal = null;
          this.toast("Rifornimento salvato sul dispositivo", "warning");
          return;
        }
        if (this.refuelForm.photo) {
          const media = await window.SCUMedia.uploadCompressed(this.refuelForm.photo.blob, this.refuelForm.photo.filename, "refuel_receipt");
          payload.receipt_photo_id = media.id;
        }
        await window.SCUApi.request("POST", "/api/refuels", payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        this.toast("Rifornimento registrato e cicli aggiornati", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async recalculateCyclesNow() {
      if (this.busyActionKey || !this.online) return;
      this.busyActionKey = "recalculateCycles";
      try {
        await window.SCUApi.request("POST", "/api/refuels/recalculate");
        await this.loadAll();
        this.toast("Cicli carburante e spartizione ricalcolati", "success");
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitRectifyRefuel() {
      this.submitting = true;
      try {
        const curr = this.rectifyForm.new_currency || "EUR";
        await window.SCUApi.request("POST", `/api/refuels/${this.rectifyForm.refuel_id}/rectify`, {
          reason: this.rectifyForm.reason,
          void_only: this.rectifyForm.void_only,
          new_odometer: this.rectifyForm.void_only ? null : Number(this.rectifyForm.new_odometer),
          new_amount: this.rectifyForm.void_only ? null : String(this.rectifyForm.new_amount),
          new_currency: this.rectifyForm.void_only ? null : curr,
          new_exchange_rate_zar_per_eur: (!this.rectifyForm.void_only && curr === "ZAR")
            ? String(this.rectifyForm.new_exchange_rate_zar_per_eur || this.zarPerEur || 20)
            : null,
          new_liters: this.rectifyForm.void_only ? null : String(this.rectifyForm.new_liters),
          new_refuel_type: this.rectifyForm.void_only ? null : this.rectifyForm.new_refuel_type,
        });
        this.modal = null;
        this.toast("Rettifica registrata e contabilità ricalcolata", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitIssue() {
      this.submitting = true;
      try {
        const payload = {
          vehicle_id: Number(this.issueForm.vehicle_id),
          category: this.issueForm.category,
          priority: this.issueForm.priority,
          description: this.issueForm.description,
        };
        if (!this.online) {
          await window.SCUSync.enqueue({
            label: `Segnalazione ${payload.category}`,
            method: "POST",
            path: "/api/issues",
            payload,
            photoBlob: this.issueForm.photo?.blob || null,
            photoFilename: this.issueForm.photo?.filename || null,
            photoField: "photo_id",
            photoEntityType: "vehicle_issue",
          });
          await this.refreshOutbox();
          this.modal = null;
          this.toast("Segnalazione salvata sul dispositivo", "warning");
          return;
        }
        if (this.issueForm.photo) {
          const media = await window.SCUMedia.uploadCompressed(this.issueForm.photo.blob, this.issueForm.photo.filename, "vehicle_issue");
          payload.photo_id = media.id;
        }
        await window.SCUApi.request("POST", "/api/issues", payload, {
          "X-Idempotency-Key": window.SCUApi.newIdempotencyKey(),
        });
        this.modal = null;
        this.toast("Segnalazione inviata", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitIssueEdit() {
      this.submitting = true;
      try {
        await window.SCUApi.request("PATCH", `/api/issues/${this.issueEditForm.id}`, {
          status: this.issueEditForm.status,
          priority: this.issueEditForm.priority,
          admin_notes: this.issueEditForm.admin_notes,
        });
        this.modal = null;
        this.toast("Segnalazione aggiornata", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitSettlement() {
      if (Number(this.settlementForm.from_user_id) === Number(this.settlementForm.to_user_id)) {
        this.toast("Seleziona due volontari diversi per registrare un pareggiamento", "danger");
        return;
      }
      this.submitting = true;
      try {
        const curr = this.settlementForm.currency || "EUR";
        await window.SCUApi.request("POST", "/api/accounting/settlements", {
          from_user_id: Number(this.settlementForm.from_user_id),
          to_user_id: Number(this.settlementForm.to_user_id),
          amount: String(this.settlementForm.amount),
          currency: curr,
          exchange_rate_zar_per_eur: curr === "ZAR" ? String(this.settlementForm.exchange_rate_zar_per_eur || this.zarPerEur || 20) : null,
          payment_method: this.settlementForm.payment_method,
          budget_id: this.settlementForm.budget_id ? Number(this.settlementForm.budget_id) : null,
          notes: this.settlementForm.notes || null,
        }, { "X-Idempotency-Key": window.SCUApi.newIdempotencyKey() });
        this.modal = null;
        this.toast("Pareggiamento registrato nel ledger", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitCancelSettlement() {
      this.submitting = true;
      try {
        await window.SCUApi.request("POST", `/api/accounting/settlements/${this.cancelSettlementForm.settlement_id}/cancel`, {
          reason: this.cancelSettlementForm.reason,
        });
        this.modal = null;
        this.toast("Pareggiamento annullato e saldi ripristinati", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitAdjustment() {
      this.submitting = true;
      try {
        const curr = this.adjustmentForm.currency || "EUR";
        const endpoint = this.adjustmentForm.kind === "reimbursement"
          ? "/api/accounting/reimbursements"
          : "/api/accounting/common-fund";
        await window.SCUApi.request("POST", endpoint, {
          user_id: Number(this.adjustmentForm.user_id),
          amount: String(this.adjustmentForm.amount),
          currency: curr,
          exchange_rate_zar_per_eur: curr === "ZAR" ? String(this.adjustmentForm.exchange_rate_zar_per_eur || this.zarPerEur || 20) : null,
          description: this.adjustmentForm.description,
          budget_id: this.adjustmentForm.budget_id ? Number(this.adjustmentForm.budget_id) : null,
        });
        this.modal = null;
        this.toast("Movimento registrato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async assignUserToGroup(u, newBudgetId) {
      if (this.busyActionKey) return;
      this.busyActionKey = `userGroup:${u.id}`;
      try {
        const targetId = newBudgetId ? Number(newBudgetId) : null;
        await window.SCUApi.request("PATCH", `/api/users/${u.id}`, {
          budget_ids: targetId ? [targetId] : [],
        });
        const gName = targetId ? this.groupNameById(targetId) : "";
        this.toast(gName ? `${u.full_name} assegnato a ${gName}` : `${u.full_name} rimosso dal gruppo`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitUser() {
      this.submitting = true;
      try {
        const cleanEmail = (this.userForm.email || "").trim() || null;
        const selectedBudgetIds = (this.userForm.budget_ids || []).map(Number);
        if (this.userForm.id) {
          await window.SCUApi.request("PATCH", `/api/users/${this.userForm.id}`, {
            full_name: this.userForm.full_name,
            email: cleanEmail,
            role: this.userForm.role,
            budget_ids: selectedBudgetIds,
          });
        } else {
          await window.SCUApi.request("POST", "/api/users", {
            full_name: this.userForm.full_name,
            email: cleanEmail,
            role: this.userForm.role,
            budget_ids: selectedBudgetIds,
          });
        }
        this.modal = null;
        this.toast("Utente salvato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async toggleUserActive(u) {
      if (this.busyActionKey) return;
      this.busyActionKey = `user:${u.id}`;
      try {
        const action = u.is_active ? "deactivate" : "reactivate";
        await window.SCUApi.request("POST", `/api/users/${u.id}/${action}`);
        this.toast(u.is_active ? "Utente disattivato" : "Utente riattivato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitVehicle() {
      this.submitting = true;
      try {
        const payload = {
          name: this.vehicleForm.name,
          make: this.vehicleForm.make,
          model: this.vehicleForm.model,
          plate: this.vehicleForm.plate,
          current_odometer: Number(this.vehicleForm.current_odometer),
          status: this.vehicleForm.status,
          insurance_expiry: this.vehicleForm.insurance_expiry || null,
          inspection_expiry: this.vehicleForm.inspection_expiry || null,
          rental_start_date: this.vehicleForm.rental_start_date || null,
          rental_end_date: this.vehicleForm.rental_end_date || null,
          rental_daily_km_limit: this.vehicleForm.rental_daily_km_limit !== "" ? Number(this.vehicleForm.rental_daily_km_limit) : null,
          rental_start_odometer: this.vehicleForm.rental_start_odometer !== "" ? Number(this.vehicleForm.rental_start_odometer) : null,
          replaces_vehicle_id: this.vehicleForm.replaces_vehicle_id ? Number(this.vehicleForm.replaces_vehicle_id) : null,
          rental_rollover_km_override: this.vehicleForm.rental_rollover_km_override !== "" ? Number(this.vehicleForm.rental_rollover_km_override) : null,
          budget_id: this.vehicleForm.budget_id ? Number(this.vehicleForm.budget_id) : null,
          notes: this.vehicleForm.notes || null,
        };
        if (this.vehicleForm.id) {
          await window.SCUApi.request("PATCH", `/api/vehicles/${this.vehicleForm.id}`, payload);
        } else {
          await window.SCUApi.request("POST", "/api/vehicles", payload);
        }
        this.modal = null;
        this.toast("Veicolo salvato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitReplaceVehicle() {
      this.submitting = true;
      try {
        const f = this.replaceForm;
        const payload = {
          swap_date: f.swap_date || null,
          old_final_odometer: f.old_final_odometer !== "" && f.old_final_odometer !== null ? Number(f.old_final_odometer) : null,
          archive_old_vehicle: Boolean(f.archive_old_vehicle),
          mode: f.mode,
          new_daily_km_limit: f.new_daily_km_limit !== "" && f.new_daily_km_limit !== null ? Number(f.new_daily_km_limit) : null,
          rollover_km_override: f.rollover_km_override !== "" && f.rollover_km_override !== null ? Number(f.rollover_km_override) : null,
          notes: f.notes || null,
        };
        if (f.mode === "create") {
          payload.new_name = f.new_name;
          payload.new_make = f.new_make;
          payload.new_model = f.new_model;
          payload.new_plate = f.new_plate;
          payload.new_start_odometer = f.new_start_odometer !== "" && f.new_start_odometer !== null ? Number(f.new_start_odometer) : 0;
          payload.new_insurance_expiry = f.new_insurance_expiry || null;
          payload.new_inspection_expiry = f.new_inspection_expiry || null;
          payload.new_budget_id = f.new_budget_id ? Number(f.new_budget_id) : null;
          payload.new_notes = f.new_notes || null;
        } else {
          payload.target_vehicle_id = f.target_vehicle_id ? Number(f.target_vehicle_id) : null;
          payload.new_start_odometer = f.new_start_odometer !== "" && f.new_start_odometer !== null ? Number(f.new_start_odometer) : null;
        }
        const res = await window.SCUApi.request("POST", `/api/vehicles/${f.old_vehicle_id}/replace`, payload);
        this.modal = null;
        const rKm = Number(res.rollover_km || 0);
        const rStr = `${rKm >= 0 ? "+" : ""}${rKm.toLocaleString("it-IT")} km`;
        this.toast(`Sostituzione completata: ${res.new_vehicle.name} (rollover ${rStr})`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async deleteOrArchiveVehicle(v) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: `Rimuovi "${v.name}"`,
        message: `Rimuovere "${v.name}" (${v.plate})? Se ha viaggi o rifornimenti registrati verrà archiviato preservando lo storico.`,
        confirmLabel: "Rimuovi veicolo",
      });
      if (!ok) return;
      this.busyActionKey = `veh:${v.id}`;
      try {
        const res = await window.SCUApi.request("DELETE", `/api/vehicles/${v.id}`);
        this.toast(res.mode === "deleted" ? "Veicolo eliminato" : "Veicolo archiviato (storico preservato)", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async restoreVehicle(v) {
      if (this.busyActionKey) return;
      this.busyActionKey = `vehRestore:${v.id}`;
      try {
        await window.SCUApi.request("POST", `/api/vehicles/${v.id}/restore`);
        this.toast("Veicolo ripristinato nella flotta attiva", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async assignVehicleToGroup(v, newBudgetId) {
      if (this.busyActionKey) return;
      this.busyActionKey = `vehGroup:${v.id}`;
      try {
        const targetId = newBudgetId ? Number(newBudgetId) : null;
        await window.SCUApi.request("PATCH", `/api/vehicles/${v.id}`, { budget_id: targetId });
        const gName = targetId ? this.groupNameById(targetId) : "";
        this.toast(gName ? `${v.name} assegnato a ${gName}` : `${v.name} impostato come condiviso (nessun gruppo)`, "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitBudget() {
      this.submitting = true;
      try {
        const trimmedName = (this.budgetForm.name || "").trim();
        let effectiveGroup = (this.budgetForm.group_name || "").trim();
        if (!effectiveGroup || (this.budgetForm.original_name && effectiveGroup === this.budgetForm.original_name)) {
          effectiveGroup = trimmedName;
        }
        const selectedVehIds = (this.budgetForm.vehicle_ids || []).map(Number);
        const curr = this.budgetForm.currency || "EUR";
        const payload = {
          name: trimmedName,
          category: this.budgetForm.category,
          group_name: effectiveGroup || null,
          allocated_amount: String(this.budgetForm.allocated_amount || "0"),
          currency: curr,
          exchange_rate_zar_per_eur: curr === "ZAR" ? String(this.budgetForm.exchange_rate_zar_per_eur || this.zarPerEur || 20) : null,
          vehicle_id: selectedVehIds.length > 0 ? selectedVehIds[0] : null,
          vehicle_ids: selectedVehIds,
          period_start: this.budgetForm.period_start || null,
          period_end: this.budgetForm.period_end || null,
          alert_threshold_pct: Number(this.budgetForm.alert_threshold_pct || 80),
          auto_track_work_costs: Boolean(this.budgetForm.auto_track_work_costs),
          auto_track_members_personal: Boolean(this.budgetForm.auto_track_members_personal),
          member_ids: this.budgetForm.member_ids,
          notes: this.budgetForm.notes || null,
        };
        let saved;
        if (this.budgetForm.id) {
          saved = await window.SCUApi.request("PATCH", `/api/budgets/${this.budgetForm.id}`, payload);
        } else {
          saved = await window.SCUApi.request("POST", "/api/budgets", payload);
        }
        this.modal = null;
        this.toast(this.budgetForm.id ? "Profilo gruppo aggiornato" : `Creato ${saved.name}`, "success");
        await this.loadAll();
        if (!this.budgetForm.id && saved && saved.id) {
          await this.selectActiveBudget(String(saved.id));
        }
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitBudgetTx() {
      this.submitting = true;
      try {
        const curr = this.budgetTxForm.currency || "EUR";
        await window.SCUApi.request("POST", `/api/budgets/${this.budgetTxForm.budget_id}/transactions`, {
          tx_type: this.budgetTxForm.tx_type,
          amount: String(this.budgetTxForm.amount),
          currency: curr,
          exchange_rate_zar_per_eur: curr === "ZAR" ? String(this.budgetTxForm.exchange_rate_zar_per_eur || this.zarPerEur || 20) : null,
          description: this.budgetTxForm.description,
          vehicle_id: this.budgetTxForm.vehicle_id ? Number(this.budgetTxForm.vehicle_id) : null,
        });
        this.modal = null;
        this.toast("Movimento budget registrato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async deleteOrArchiveBudget(b) {
      if (this.busyActionKey) return;
      const ok = await this.openConfirm({
        title: `Rimuovi "${b.name}"`,
        message: `Rimuovere il gruppo "${b.name}"? Se ha movimenti collegati verrà archiviato preservando i dati contabili.`,
        confirmLabel: "Rimuovi gruppo",
      });
      if (!ok) return;
      this.busyActionKey = `budget:${b.id}`;
      try {
        const res = await window.SCUApi.request("DELETE", `/api/budgets/${b.id}`);
        if (String(this.activeBudgetId) === String(b.id)) {
          this.activeBudgetId = "";
          try {
            sessionStorage.setItem(this.sessionBudgetKey(), "__ALL__");
          } catch (_) {}
        }
        this.modal = null;
        this.toast(res.mode === "deleted" ? "Profilo gruppo eliminato" : "Profilo gruppo archiviato", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.busyActionKey = null;
      }
    },

    async submitVehicleDoc() {
      this.submitting = true;
      try {
        let mediaId = null;
        if (this.vehicleDocForm.file) {
          const form = new FormData();
          form.append("file", this.vehicleDocForm.file);
          form.append("entity_type", "vehicle_document");
          form.append("entity_id", String(this.vehicleDocForm.vehicle_id));
          form.append("allow_pdf", "true");
          const resp = await fetch("/api/media/upload", { method: "POST", body: form, credentials: "same-origin" });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.detail || "Errore upload documento");
          mediaId = data.id;
        }
        await window.SCUApi.request("POST", `/api/vehicles/${this.vehicleDocForm.vehicle_id}/documents`, {
          title: this.vehicleDocForm.title,
          doc_type: this.vehicleDocForm.doc_type,
          expiry_date: this.vehicleDocForm.expiry_date || null,
          media_file_id: mediaId,
          notes: this.vehicleDocForm.notes || null,
        });
        this.modal = null;
        this.toast("Documento allegato al veicolo", "success");
        await this.openVehicleDetail(this.vehicleDocForm.vehicle_id);
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async submitReconstruct() {
      this.submitting = true;
      try {
        await window.SCUApi.request("POST", `/api/trips/anomalies/${this.reconstructForm.anomaly_id}/reconstruct`, {
          driver_id: this.reconstructForm.dismiss ? null : Number(this.reconstructForm.driver_id),
          trip_type: this.reconstructForm.trip_type,
          destination: this.reconstructForm.destination,
          passenger_ids: this.reconstructForm.passenger_ids,
          resolution_notes: this.reconstructForm.resolution_notes,
          dismiss: this.reconstructForm.dismiss,
        });
        this.modal = null;
        this.toast("Anomalia chilometrica gestita", "success");
        await this.loadAll();
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    buildReportQuery() {
      const p = new URLSearchParams();
      if (this.reportFilters.vehicle_id) {
        p.set("vehicle_id", this.reportFilters.vehicle_id);
        if (this.reportFilters.include_chain === false) p.set("include_chain", "false");
      }
      if (this.reportFilters.driver_id) p.set("driver_id", this.reportFilters.driver_id);
      if (this.reportFilters.user_id) p.set("user_id", this.reportFilters.user_id);
      if (this.reportFilters.budget_id) p.set("budget_id", this.reportFilters.budget_id);
      if (this.reportFilters.trip_type) p.set("trip_type", this.reportFilters.trip_type);
      if (this.reportFilters.destination) p.set("destination", this.reportFilters.destination);
      if (this.reportFilters.date_from) p.set("date_from", this.reportFilters.date_from + "T00:00:00");
      if (this.reportFilters.date_to) p.set("date_to", this.reportFilters.date_to + "T23:59:59");
      const qs = p.toString();
      return qs ? `?${qs}` : "";
    },

    async loadReportPreview() {
      if (!this.online) return;
      try {
        const qs = this.buildReportQuery();
        this.reportPreview = await window.SCUApi.request("GET", `/api/reports/${this.reportFilters.kind}${qs}`);
      } catch (err) {
        this.toast(err.message, "danger");
      }
    },

    downloadReportUrl(fmt) {
      return `/api/reports/${this.reportFilters.kind}/${fmt}${this.buildReportQuery()}`;
    },

    async saveSettings() {
      this.submitting = true;
      try {
        const res = await window.SCUApi.request("PUT", "/api/admin/settings", { settings: this.settingsData });
        if (this.settingsData && this.settingsData.zar_per_eur) {
          const parsedRate = Number(this.settingsData.zar_per_eur);
          if (parsedRate > 0) this.zarPerEur = parsedRate;
        }
        if (res && Number(res.recalculated_vehicles || 0) > 0) {
          this.toast(`Impostazioni salvate e saldi ricalcolati (${res.recalculated_vehicles} veicoli)`, "success");
        } else {
          this.toast("Impostazioni salvate", "success");
        }
        await Promise.all([
          this.loadDashboard(),
          this.tab === "accounting" ? this.loadAccounting() : Promise.resolve(),
          this.tab === "refuels" ? this.loadRefuels() : Promise.resolve(),
        ]);
      } catch (err) {
        this.toast(err.message, "danger");
      } finally {
        this.submitting = false;
      }
    },

    async checkForgottenNow() {
      try {
        const res = await window.SCUApi.request("POST", "/api/admin/check-forgotten");
        this.toast(`Verifica completata (${res.notified_count} viaggi dimenticati notificati)`, "info");
        await this.loadDashboard();
      } catch (err) {
        this.toast(err.message, "danger");
      }
    },
  };
};
