// Compressione lato client delle fotografie del cruscotto e scontrini
// Ridimensiona a max 1200px, formato WebP preferenziale (fallback JPEG), target 150-300 KB
window.SCUMedia = {
  async compressImage(file, maxDimension = 1200, targetMaxBytes = 280 * 1024) {
    if (!file) throw new Error("Nessun file selezionato");
    const bitmap = await createImageBitmap(file);
    let width = bitmap.width;
    let height = bitmap.height;

    if (width > maxDimension || height > maxDimension) {
      if (width >= height) {
        height = Math.round((height * maxDimension) / width);
        width = maxDimension;
      } else {
        width = Math.round((width * maxDimension) / height);
        height = maxDimension;
      }
    }

    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(bitmap, 0, 0, width, height);
    bitmap.close();

    const tryExport = (mime, quality) =>
      new Promise((resolve) => canvas.toBlob((blob) => resolve(blob), mime, quality));

    // Verifica supporto WebP nel browser, fallback JPEG
    let mime = "image/webp";
    const probe = await tryExport("image/webp", 0.8);
    if (!probe || probe.type !== "image/webp") {
      mime = "image/jpeg";
    }

    let bestBlob = probe;
    for (const q of [0.82, 0.72, 0.62, 0.52, 0.42]) {
      const candidate = await tryExport(mime, q);
      if (candidate) {
        bestBlob = candidate;
        if (candidate.size <= targetMaxBytes) break;
      }
    }

    const ext = mime === "image/webp" ? "webp" : "jpg";
    return {
      blob: bestBlob,
      filename: `photo_${Date.now()}.${ext}`,
      sizeKB: Math.round(bestBlob.size / 1024),
      width,
      height,
      previewUrl: URL.createObjectURL(bestBlob),
    };
  },

  async uploadCompressed(blob, filename, entityType, entityId = null) {
    const form = new FormData();
    form.append("file", blob, filename);
    if (entityType) form.append("entity_type", entityType);
    if (entityId !== null) form.append("entity_id", String(entityId));
    const resp = await fetch("/api/media/upload", {
      method: "POST",
      body: form,
      credentials: "same-origin",
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: "Errore upload foto" }));
      throw new Error(err.detail || "Errore upload foto");
    }
    return resp.json();
  },
};
