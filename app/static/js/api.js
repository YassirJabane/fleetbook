// Client HTTP centralizzato con gestione errori e chiavi di idempotenza
window.SCUApi = {
  newIdempotencyKey() {
    if (crypto && crypto.randomUUID) return crypto.randomUUID();
    return "idem-" + Date.now() + "-" + Math.random().toString(16).slice(2);
  },

  async request(method, path, body = null, headers = {}) {
    const opts = {
      method,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...headers,
      },
    };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `Errore HTTP ${resp.status}`);
      err.status = resp.status;
      err.payload = data;
      throw err;
    }
    return data;
  },
};
