// Gestore coda operazioni offline + sincronizzazione con stati espliciti
window.SCUSync = {
  async enqueue({ label, method, path, payload, photoBlob = null, photoFilename = null, photoField = null, photoEntityType = null }) {
    const id = window.SCUApi.newIdempotencyKey();
    const item = {
      id,
      idempotencyKey: id,
      label,
      method,
      path,
      payload,
      photoBlob,
      photoFilename,
      photoField,
      photoEntityType,
      status: "SAVED_LOCAL", // SAVED_LOCAL -> PENDING_SYNC -> SYNCED / SYNC_ERROR
      statusLabel: "Salvato sul dispositivo",
      errorMessage: null,
      createdAt: Date.now(),
    };
    await window.SCUDB.putOutbox(item);
    return item;
  },

  async flushQueue(onUpdate = null) {
    if (!navigator.onLine) return { synced: 0, errors: 0 };
    const items = await window.SCUDB.listOutbox();
    let synced = 0;
    let errors = 0;

    for (const item of items) {
      if (item.status === "SYNCED") continue;
      item.status = "PENDING_SYNC";
      item.statusLabel = "In attesa di sincronizzazione";
      item.errorMessage = null;
      await window.SCUDB.putOutbox(item);
      if (onUpdate) await onUpdate();

      try {
        const body = { ...item.payload };
        if (item.photoBlob && item.photoField) {
          const uploaded = await window.SCUMedia.uploadCompressed(
            item.photoBlob,
            item.photoFilename || "offline.webp",
            item.photoEntityType || "offline"
          );
          body[item.photoField] = uploaded.id;
        }
        await window.SCUApi.request(item.method, item.path, body, {
          "X-Idempotency-Key": item.idempotencyKey,
        });
        item.status = "SYNCED";
        item.statusLabel = "Sincronizzato";
        item.photoBlob = null;
        await window.SCUDB.putOutbox(item);
        synced++;
      } catch (err) {
        item.status = "SYNC_ERROR";
        item.statusLabel = "Errore di sincronizzazione";
        item.errorMessage = err.message || "Errore sconosciuto";
        await window.SCUDB.putOutbox(item);
        errors++;
      }
      if (onUpdate) await onUpdate();
    }
    return { synced, errors };
  },
};
