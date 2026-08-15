/* ============================================================
   LOADPLANNER PRO — QR & Barcode Camera Engine
   ------------------------------------------------------------
   Camera control + symbol decoding for the operator station.

   Decoding runs on the native BarcodeDetector when the browser
   ships one, and otherwise falls back to posting a JPEG frame to
   /qr/decode, where zxing-cpp reads QR codes and every 1D
   symbology (Code 128, EAN-13, UPC, Code 39…). Every camera
   preference is persisted per device in localStorage.
   ============================================================ */

const QRScanner = {
  STORAGE_KEY: 'lp_qr_camera_settings',

  /** Symbology sets offered in the settings panel. */
  SYMBOLOGY_SETS: {
    qr:   { label: 'QR codes only',        formats: ['qr_code'] },
    both: { label: 'QR codes + barcodes',  formats: ['qr_code', 'code_128', 'code_39', 'ean_13', 'ean_8', 'upc_a', 'upc_e', 'itf', 'codabar', 'data_matrix'] },
    oned: { label: 'Barcodes only (1D)',   formats: ['code_128', 'code_39', 'ean_13', 'ean_8', 'upc_a', 'upc_e', 'itf', 'codabar'] },
  },

  DEFAULTS: {
    deviceId: '',            // '' = let the browser pick
    facingMode: 'environment',
    // Top resolution by default: fixed-focus laptop webcams are soft, and extra
    // pixels on the symbol are the cheapest way to buy back readability.
    resolution: '1920x1080',
    engine: 'auto',          // auto | native | server
    symbologies: 'both',     // qr | both | oned
    scanIntervalMs: 250,     // how often a frame is decoded
    cooldownMs: 2500,        // anti-double-scan lock on the same code
    zoom: 0,                 // 0 = leave the camera at its default
    torch: false,
    beep: true,
    vibrate: true,
    mirror: false,
    autoLookup: true,        // look the product up as soon as a code is read
  },

  settings: null,
  devices: [],

  _stream: null,
  _video: null,
  _canvas: null,
  _ctx: null,
  _detector: null,
  _timer: null,
  _busy: false,
  _running: false,
  _engine: 'native',
  _lastCode: '',
  _lastAt: 0,
  _lastFormat: '',
  _audioCtx: null,
  _serverEngine: '',
  _nativeFormats: [],
  _sharpness: 0,
  _lastQualityAt: 0,

  _onDetect: null,
  _onStatus: null,
  _onError: null,
  _onQuality: null,

  // ── Settings ────────────────────────────────────────────────
  loadSettings() {
    if (this.settings) return this.settings;
    let stored = {};
    try { stored = JSON.parse(localStorage.getItem(this.STORAGE_KEY) || '{}') || {}; } catch { stored = {}; }
    this.settings = { ...this.DEFAULTS, ...stored };
    return this.settings;
  },

  saveSettings(patch = {}) {
    this.settings = { ...this.loadSettings(), ...patch };
    try { localStorage.setItem(this.STORAGE_KEY, JSON.stringify(this.settings)); } catch {}
    return this.settings;
  },

  resetSettings() {
    this.settings = { ...this.DEFAULTS };
    try { localStorage.removeItem(this.STORAGE_KEY); } catch {}
    return this.settings;
  },

  // ── Capability probing ──────────────────────────────────────
  cameraSupported() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  },

  /** Formats the requested symbology set that this browser can actually decode. */
  async nativeFormats() {
    if (!('BarcodeDetector' in window)) return [];
    const wanted = (this.SYMBOLOGY_SETS[this.loadSettings().symbologies] || this.SYMBOLOGY_SETS.both).formats;
    try {
      const supported = await window.BarcodeDetector.getSupportedFormats();
      return wanted.filter(f => supported.includes(f));
    } catch { return []; }
  },

  async nativeDecoderSupported() {
    return (await this.nativeFormats()).length > 0;
  },

  /** Symbology set the current decoder will actually search for. */
  wantsOneD() {
    return this.loadSettings().symbologies !== 'qr';
  },

  /** Cameras are only labelled after permission is granted, so call this after start() too. */
  async listDevices() {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    try {
      const all = await navigator.mediaDevices.enumerateDevices();
      this.devices = all
        .filter(d => d.kind === 'videoinput')
        .map((d, i) => ({ deviceId: d.deviceId, label: d.label || `Camera ${i + 1}` }));
    } catch { this.devices = []; }
    return this.devices;
  },

  /** Live torch/zoom support for the running track. */
  capabilities() {
    const track = this._track();
    if (!track || !track.getCapabilities) return { torch: false, zoom: null };
    let caps = {};
    try { caps = track.getCapabilities() || {}; } catch { caps = {}; }
    return {
      torch: 'torch' in caps,
      zoom: 'zoom' in caps ? { min: caps.zoom.min, max: caps.zoom.max, step: caps.zoom.step || 0.1 } : null,
    };
  },

  _track() {
    return this._stream ? (this._stream.getVideoTracks()[0] || null) : null;
  },

  activeCameraLabel() {
    const track = this._track();
    return track ? (track.label || 'Camera') : '';
  },

  isRunning() { return this._running; },
  engine() { return this._engine; },

  // ── Lifecycle ───────────────────────────────────────────────
  async start({ video, onDetect, onStatus, onError, onQuality }) {
    const s = this.loadSettings();
    this._video = video;
    this._onDetect = onDetect || null;
    this._onStatus = onStatus || null;
    this._onError = onError || null;
    this._onQuality = onQuality || null;

    if (!this.cameraSupported()) {
      const reason = window.isSecureContext === false
        ? 'Camera blocked: open this page over http://localhost or HTTPS.'
        : 'This browser does not expose a camera API.';
      this._fail(reason);
      return false;
    }

    this.stop();

    const [w, h] = String(s.resolution || '1280x720').split('x').map(n => parseInt(n, 10) || 0);
    const videoConstraints = {
      width:  { ideal: w || 1280 },
      height: { ideal: h || 720 },
    };
    if (s.deviceId) videoConstraints.deviceId = { exact: s.deviceId };
    else videoConstraints.facingMode = { ideal: s.facingMode || 'environment' };

    this._status('Requesting camera…');
    try {
      this._stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraints, audio: false });
    } catch (err) {
      // A pinned camera that vanished should not dead-end the operator.
      if (s.deviceId && (err.name === 'OverconstrainedError' || err.name === 'NotFoundError')) {
        this.saveSettings({ deviceId: '' });
        return this.start({ video, onDetect, onStatus, onError });
      }
      this._fail(this._explain(err));
      return false;
    }

    this._video.srcObject = this._stream;
    this._video.setAttribute('playsinline', 'true');
    this._video.muted = true;
    this._video.style.transform = s.mirror ? 'scaleX(-1)' : '';
    try { await this._video.play(); } catch {}

    if (!this._canvas) {
      this._canvas = document.createElement('canvas');
      this._ctx = this._canvas.getContext('2d', { willReadFrequently: true });
    }

    this._nativeFormats = await this.nativeFormats();
    const native = this._nativeFormats.length > 0;
    this._engine = s.engine === 'server' ? 'server'
                 : s.engine === 'native' ? 'native'
                 : (native ? 'native' : 'server');

    if (this._engine === 'native') {
      if (!native) { this._engine = 'server'; }
      else {
        try { this._detector = new window.BarcodeDetector({ formats: this._nativeFormats }); }
        catch { this._engine = 'server'; }
      }
    }

    await this.applyTrackSettings();
    await this.listDevices();

    this._running = true;
    this._lastCode = '';
    this._lastAt = 0;
    this._timer = setInterval(() => this._tick(), Math.max(80, parseInt(s.scanIntervalMs, 10) || 250));
    this._status(`Scanning — ${(this.SYMBOLOGY_SETS[s.symbologies] || this.SYMBOLOGY_SETS.both).label.toLowerCase()}`);
    return true;
  },

  stop() {
    this._running = false;
    if (this._timer) { clearInterval(this._timer); this._timer = null; }
    if (this._stream) {
      this._stream.getTracks().forEach(t => { try { t.stop(); } catch {} });
      this._stream = null;
    }
    if (this._video) { try { this._video.srcObject = null; } catch {} }
    this._busy = false;
  },

  async restart() {
    if (!this._video) return false;
    return this.start({
      video: this._video, onDetect: this._onDetect, onStatus: this._onStatus,
      onError: this._onError, onQuality: this._onQuality,
    });
  },

  /** Push torch/zoom/mirror onto the live track without reopening the camera. */
  async applyTrackSettings() {
    const s = this.loadSettings();
    if (this._video) this._video.style.transform = s.mirror ? 'scaleX(-1)' : '';

    const track = this._track();
    if (!track || !track.applyConstraints) return;

    const caps = this.capabilities();
    const advanced = [];
    if (caps.torch) advanced.push({ torch: !!s.torch });
    if (caps.zoom && Number(s.zoom) > 0) {
      const z = Math.min(caps.zoom.max, Math.max(caps.zoom.min, Number(s.zoom)));
      advanced.push({ zoom: z });
    }
    if (!advanced.length) return;
    try { await track.applyConstraints({ advanced }); } catch {}
  },

  /** Re-time the decode loop after a scan-rate change, without reopening the camera. */
  applyLoopInterval() {
    if (!this._running) return;
    const s = this.loadSettings();
    if (this._timer) clearInterval(this._timer);
    this._timer = setInterval(() => this._tick(), Math.max(80, parseInt(s.scanIntervalMs, 10) || 250));
  },

  /** Release the duplicate lock so the same label can be scanned again on demand. */
  resetLock() { this._lastCode = ''; this._lastAt = 0; this._lastFormat = ''; },

  // ── Scan loop ───────────────────────────────────────────────
  async _tick() {
    if (!this._running || this._busy) return;
    const video = this._video;
    if (!video || video.readyState < 2 || !video.videoWidth) return;

    this._busy = true;
    try {
      this._canvas.width = video.videoWidth;
      this._canvas.height = video.videoHeight;
      this._ctx.drawImage(video, 0, 0, this._canvas.width, this._canvas.height);

      const hit = this._engine === 'native'
        ? await this._decodeNative()
        : await this._decodeServer();

      if (hit && hit.value) this._handleCode(hit.value, hit.format);
    } catch (err) {
      // A single unreadable frame is normal — keep the loop alive.
    } finally {
      this._busy = false;
    }
  },

  async _decodeNative() {
    if (!this._detector) return null;
    const results = await this._detector.detect(this._canvas);
    if (!results || !results.length) return null;
    return {
      value: String(results[0].rawValue || '').trim(),
      format: String(results[0].format || 'unknown'),
    };
  },

  async _decodeServer() {
    // 0.92, not 0.7: JPEG ringing at low quality eats the thin bars of a Code 128
    // and the fine modules of a dense QR — exactly the detail the decoder needs.
    const blob = await new Promise(resolve => this._canvas.toBlob(resolve, 'image/jpeg', 0.92));
    if (!blob) return null;
    const form = new FormData();
    form.append('frame', blob, 'frame.jpg');
    const resp = await fetch(`/qr/decode?one_d=${this.wantsOneD() ? 'true' : 'false'}`, {
      method: 'POST', body: form,
    });
    if (!resp.ok) return null;
    const data = await resp.json().catch(() => ({}));
    if (data && data.engine) this._serverEngine = data.engine;
    if (data && typeof data.sharpness === 'number' && !data.code) this._noteQuality(data.sharpness);
    return data && data.code ? { value: String(data.code), format: String(data.format || 'unknown') } : null;
  },

  /** Turn a failed frame into advice instead of silence. */
  _noteQuality(sharpness) {
    this._sharpness = sharpness;
    const now = Date.now();
    if (now - this._lastQualityAt < 1200) return;   // don't thrash the status line
    this._lastQualityAt = now;

    let hint;
    if (sharpness < 30) {
      hint = `Too blurry (focus ${Math.round(sharpness)}) — move the label to arm's length, ~40-60 cm`;
    } else if (sharpness < 80) {
      hint = `Soft (focus ${Math.round(sharpness)}) — hold steady, or make the code bigger`;
    } else {
      hint = `Sharp (focus ${Math.round(sharpness)}) — no code in view; centre it in the box`;
    }
    this._status(hint);
    if (this._onQuality) this._onQuality(sharpness, hint);
  },

  _handleCode(rawValue, format = '') {
    const s = this.loadSettings();
    const now = Date.now();
    const code = String(rawValue || '').trim();
    if (!code) return;

    // Anti-double-scan: the same label sitting in frame must not fire twice.
    if (code === this._lastCode && (now - this._lastAt) < (parseInt(s.cooldownMs, 10) || 0)) {
      this._lastAt = now;
      this._status('Same code still in view — hold a different label or press Rescan.');
      return;
    }

    this._lastCode = code;
    this._lastAt = now;
    this._lastFormat = format;
    this.feedback();
    if (this._onDetect) this._onDetect(code, format);
  },

  // ── Feedback ────────────────────────────────────────────────
  feedback() {
    const s = this.loadSettings();
    if (s.vibrate && navigator.vibrate) { try { navigator.vibrate(60); } catch {} }
    if (!s.beep) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!this._audioCtx) this._audioCtx = new Ctx();
      if (this._audioCtx.state === 'suspended') this._audioCtx.resume();
      const osc = this._audioCtx.createOscillator();
      const gain = this._audioCtx.createGain();
      osc.type = 'sine';
      osc.frequency.value = 1180;
      gain.gain.setValueAtTime(0.0001, this._audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.22, this._audioCtx.currentTime + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, this._audioCtx.currentTime + 0.14);
      osc.connect(gain); gain.connect(this._audioCtx.destination);
      osc.start(); osc.stop(this._audioCtx.currentTime + 0.15);
    } catch {}
  },

  // ── Still-image decoding (upload a photo of a label) ─────────
  async decodeFile(file) {
    if (!file) return null;
    const form = new FormData();
    form.append('frame', file, file.name || 'upload.jpg');
    const resp = await fetch(`/qr/decode?one_d=${this.wantsOneD() ? 'true' : 'false'}`, {
      method: 'POST', body: form,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    if (data.engine) this._serverEngine = data.engine;
    return data.code ? { value: String(data.code), format: String(data.format || 'unknown') } : null;
  },

  /** Human label for the decoder actually in play — shown under the settings panel. */
  engineLabel() {
    if (this._engine === 'native') {
      return `browser · ${this._nativeFormats.length} format(s)`;
    }
    return this._serverEngine === 'zxing-cpp'
      ? 'server · zxing-cpp (QR + barcodes)'
      : this._serverEngine === 'opencv-qr' ? 'server · OpenCV (QR only)' : 'server';
  },

  // ── Internals ───────────────────────────────────────────────
  _status(msg) { if (this._onStatus) this._onStatus(msg); },

  _fail(msg) {
    this._running = false;
    if (this._onError) this._onError(msg); else console.error(msg);
  },

  _explain(err) {
    switch (err && err.name) {
      case 'NotAllowedError':
      case 'PermissionDeniedError':
        return 'Camera permission denied. Allow camera access in the browser address bar, then start again.';
      case 'NotFoundError':
      case 'DevicesNotFoundError':
        return 'No camera found on this device.';
      case 'NotReadableError':
      case 'TrackStartError':
        return 'Camera is already in use by another application. Close it and retry.';
      case 'OverconstrainedError':
        return 'The selected camera cannot deliver that resolution. Pick a lower resolution in Camera Settings.';
      case 'SecurityError':
        return 'Camera blocked by the browser. Use http://localhost or HTTPS.';
      default:
        return `Camera unavailable: ${err && err.message ? err.message : 'unknown error'}`;
    }
  },
};

window.addEventListener('beforeunload', () => QRScanner.stop());
