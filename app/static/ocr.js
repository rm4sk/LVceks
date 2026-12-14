(() => {
  'use strict';

  // Client-side OCR powered by Tesseract.js running in a Web Worker on the
  // user's own device (host machine browser) instead of the remote server.
  // Language data (lav.traineddata, eng.traineddata) is served from /tessdata/
  // by this app itself and cached by Tesseract.js in IndexedDB.

  const CDN_SCRIPT = 'https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js';

  let loadPromise = null;
  let workerPromise = null;
  let activeProgressCb = null;

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = src;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => {
        script.remove();
        reject(new Error(`Failed to load ${src}`));
      };
      document.head.appendChild(script);
    });
  }

  async function ensureTesseract(onStatus) {
    if (window.Tesseract && typeof window.Tesseract.createWorker === 'function') {
      return window.Tesseract;
    }
    if (!loadPromise) {
      loadPromise = (async () => {
        if (onStatus) onStatus('engine', 0);
        await loadScript(CDN_SCRIPT);
        if (!window.Tesseract) {
          throw new Error('Tesseract.js failed to initialize');
        }
        return window.Tesseract;
      })().catch((err) => {
        loadPromise = null;
        throw err;
      });
    }
    return loadPromise;
  }

  async function getWorker(onStatus) {
    const Tesseract = await ensureTesseract(onStatus);
    if (!workerPromise) {
      workerPromise = (async () => {
        if (onStatus) onStatus('lang', 0);
        const langPath = `${window.location.origin}/tessdata`;
        const worker = await Tesseract.createWorker(['lav', 'eng'], 1, {
          langPath,
          gzip: false,
          logger: (msg) => {
            if (!activeProgressCb || !msg) return;
            if (msg.status === 'recognizing text') {
              activeProgressCb('recognizing', Math.round((Number(msg.progress) || 0) * 100));
            } else if (msg.status && msg.status.includes('loading language')) {
              activeProgressCb('lang', Math.round((Number(msg.progress) || 0) * 100));
            }
          },
        });
        return worker;
      })().catch((err) => {
        workerPromise = null;
        throw err;
      });
    }
    return workerPromise;
  }

  async function decodeImage(blobOrDataUrl) {
    let blob;
    if (typeof blobOrDataUrl === 'string') {
      const resp = await fetch(blobOrDataUrl);
      blob = await resp.blob();
    } else {
      blob = blobOrDataUrl;
    }

    if (typeof createImageBitmap === 'function') {
      return createImageBitmap(blob);
    }
    return new Promise((resolve, reject) => {
      const img = new Image();
      const url = URL.createObjectURL(blob);
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve(img);
      };
      img.onerror = (e) => {
        URL.revokeObjectURL(url);
        reject(e);
      };
      img.src = url;
    });
  }

  async function preprocessImageToCanvas(blobOrDataUrl, rotationDeg = 0) {
    const bitmap = await decodeImage(blobOrDataUrl);
    const rawW = bitmap.width || bitmap.naturalWidth;
    const rawH = bitmap.height || bitmap.naturalHeight;
    if (!rawW || !rawH) {
      if (typeof bitmap.close === 'function') bitmap.close();
      throw new Error('Could not decode image');
    }

    const quarter = ((rotationDeg % 360) + 360) % 360;
    const swapped = quarter === 90 || quarter === 270;
    const srcW = swapped ? rawH : rawW;
    const srcH = swapped ? rawW : rawH;

    // Scale to OCR-friendly dimensions: upscale narrow thermal receipts (~346 px),
    // downscale huge camera shots so browser WASM stays crisp and fast.
    let targetW = srcW;
    let targetH = srcH;
    const maxSide = Math.max(srcW, srcH);
    if (srcW < 950 && maxSide < 1800) {
      const factor = Math.min(3.0, 1050 / srcW);
      targetW = Math.round(srcW * factor);
      targetH = Math.round(srcH * factor);
    } else if (maxSide > 2200) {
      const ratio = 2200 / maxSide;
      targetW = Math.round(srcW * ratio);
      targetH = Math.round(srcH * ratio);
    }

    const canvas = document.createElement('canvas');
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    if (quarter) {
      ctx.save();
      ctx.translate(targetW / 2, targetH / 2);
      ctx.rotate((quarter * Math.PI) / 180);
      const drawW = swapped ? targetH : targetW;
      const drawH = swapped ? targetW : targetH;
      ctx.drawImage(bitmap, -drawW / 2, -drawH / 2, drawW, drawH);
      ctx.restore();
    } else {
      ctx.drawImage(bitmap, 0, 0, targetW, targetH);
    }
    if (typeof bitmap.close === 'function') bitmap.close();

    // Grayscale + 1% percentile autocontrast (mirrors Pillow ImageOps.autocontrast).
    const imgData = ctx.getImageData(0, 0, targetW, targetH);
    const data = imgData.data;
    const hist = new Uint32Array(256);
    const pixelCount = targetW * targetH;

    for (let i = 0; i < data.length; i += 4) {
      const lum = Math.round(0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]);
      data[i] = data[i + 1] = data[i + 2] = lum;
      hist[lum] += 1;
    }

    const cutoff = Math.floor(pixelCount * 0.01);
    let lo = 0;
    let acc = 0;
    for (let v = 0; v < 256; v += 1) {
      acc += hist[v];
      if (acc > cutoff) {
        lo = v;
        break;
      }
    }
    let hi = 255;
    acc = 0;
    for (let v = 255; v >= 0; v -= 1) {
      acc += hist[v];
      if (acc > cutoff) {
        hi = v;
        break;
      }
    }

    if (hi > lo + 10) {
      const scale = 255 / (hi - lo);
      for (let i = 0; i < data.length; i += 4) {
        let v = Math.round((data[i] - lo) * scale);
        if (v < 0) v = 0;
        else if (v > 255) v = 255;
        data[i] = data[i + 1] = data[i + 2] = v;
      }
    }

    ctx.putImageData(imgData, 0, 0);
    return canvas;
  }

  async function recognizeImage(blobOrDataUrl, psm, onStatus, rotationDeg = 0) {
    if (onStatus) onStatus('preparing', 0);
    const canvas = await preprocessImageToCanvas(blobOrDataUrl, rotationDeg);
    const worker = await getWorker(onStatus);
    await worker.setParameters({
      tessedit_pageseg_mode: String(psm || '6'),
    });
    activeProgressCb = onStatus || null;
    try {
      const { data } = await worker.recognize(canvas);
      return String(data?.text || '');
    } finally {
      activeProgressCb = null;
    }
  }

  async function parseTextOnServer(text, filename, source) {
    const response = await fetch('/api/parse/text', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        filename: filename || '',
        source: source || 'photo',
        engine: 'browser-tesseract',
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    return data;
  }

  function scoreCandidate(res) {
    if (!res || !Array.isArray(res.items) || !res.items.length) return [-1, -1, -1e9];
    const hasTotal = Boolean(res.total_source);
    let rank = 0;
    let closeness = res.mismatch != null ? -Math.abs(res.mismatch) : -1e6;
    if (res.mismatch != null && Math.abs(res.mismatch) <= 0.02) {
      rank = hasTotal ? 2 : 1;
      closeness = 0;
    }
    return [rank, res.items.length, closeness];
  }

  function isBetter(a, b) {
    const sa = scoreCandidate(a);
    const sb = scoreCandidate(b);
    for (let i = 0; i < sa.length; i += 1) {
      if (sa[i] !== sb[i]) return sa[i] > sb[i];
    }
    return false;
  }

  async function recognizePhotoAtRotation(file, rotationDeg, onStatus) {
    const text6 = await recognizeImage(file, '6', onStatus, rotationDeg);
    if (onStatus) onStatus('parsing', 100);
    let best = null;
    let firstErr = null;
    try {
      best = await parseTextOnServer(text6, file.name, 'photo');
    } catch (err) {
      firstErr = err;
    }

    const needsRetry =
      !best ||
      best.items.length < 2 ||
      best.mismatch == null ||
      Math.abs(best.mismatch) > 0.02;

    if (needsRetry) {
      try {
        const text4 = await recognizeImage(file, '4', onStatus, rotationDeg);
        if (onStatus) onStatus('parsing', 100);
        const second = await parseTextOnServer(text4, file.name, 'photo');
        if (isBetter(second, best)) {
          best = second;
        }
      } catch (err) {
        if (!firstErr) firstErr = err;
      }
    }

    if (!best) throw firstErr || new Error('Could not recognize items from photo');
    return best;
  }

  async function recognizePhoto(file, onStatus) {
    // Detect sideways (stripped-EXIF landscape) phone shots and rotate automatically.
    let isLandscape = false;
    try {
      const probe = await decodeImage(file);
      const w = probe.width || probe.naturalWidth;
      const h = probe.height || probe.naturalHeight;
      isLandscape = w > h * 1.05;
      if (typeof probe.close === 'function') probe.close();
    } catch (_) {
      isLandscape = false;
    }

    const rotations = isLandscape ? [90, 270, 0] : [0];
    let best = null;
    let lastErr = null;
    for (const rot of rotations) {
      try {
        const res = await recognizePhotoAtRotation(file, rot, onStatus);
        if (isBetter(res, best)) best = res;
        // Stop rotating once we clearly found the upright orientation:
        // avoids running 6 full WASM passes on a minor 1-cent mismatch.
        if (
          (res.total_source && res.items.length >= 2) ||
          res.items.length >= 3
        ) {
          break;
        }
      } catch (err) {
        lastErr = err;
      }
    }
    if (!best) {
      throw lastErr || new Error('Could not recognize items from photo');
    }
    return best;
  }

  async function recognizePdf(file, onStatus) {
    // Ask the server to extract text layer (instant for Maxima) or page PNGs
    // without running server-side OCR (for image-only Rimi PDFs).
    const response = await fetch('/api/import/pdf-images', {
      method: 'POST',
      headers: {
        'Content-Type': file.type || 'application/pdf',
        'X-File-Name': encodeURIComponent(file.name || ''),
      },
      body: file,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.error || `HTTP ${response.status}`);
    }
    if (payload.mode === 'parsed' && payload.result) {
      return payload.result;
    }

    const images = Array.isArray(payload.images) ? payload.images : [];
    if (!images.length) {
      throw new Error('PDF has no readable pages');
    }

    const texts = [];
    for (let idx = 0; idx < images.length; idx += 1) {
      const pageNum = idx + 1;
      const pageText = await recognizeImage(images[idx], '6', (stage, pct) => {
        if (onStatus) onStatus(stage, pct, pageNum, images.length);
      });
      texts.push(pageText);
    }
    if (onStatus) onStatus('parsing', 100);
    return parseTextOnServer(texts.join('\n'), file.name, 'pdf');
  }

  window.LVCEKS_OCR = {
    recognizePhoto,
    recognizePdf,
  };
})();
