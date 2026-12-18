(() => {
  const scriptLoadCache = new Map();
  const BIG_PDF_SKIP_PREUPLOAD_BYTES = 8 * 1024 * 1024;
  const FAST_RENDER_PDF_BYTES = 3 * 1024 * 1024;
  const FAST_RENDER_MAX_PAGES = 5;

  const state = {
    printers: [],
    defaultPrinter: '',
    filePaperId: 'A4',
    fileMediaId: '',
    fileResolution: '',
    fileColorMode: 'gray',
    fileDuplex: 'one-sided',
    lastFilePrinter: '',
    notePaperId: 'A4',
    noteMediaId: '',
    noteResolution: '',
    noteDuplex: 'one-sided',
    lastNotePrinter: '',
    lastSettingsPrinter: '',
    defaultResolutionSetting: '',
    defaultGrayscaleSetting: true,
    settingsLoaded: false,
    uploadedFile: null,
    localFile: null,
    localPreviewUrl: null,
    localPdfDoc: null,
    localPdfPageCache: new Map(),
    localPdfRenderSeq: 0,
    localOfficePages: [],
    localOfficeStage: null,
    localOfficePageCache: new Map(),
    localOfficeRenderSeq: 0,
    hasOfficeConverter: false,
    fileSessionSeq: 0,
    preUploadSeq: 0,
    preUpload: null,
    fullSavedName: null,
    fullSavedDpi: null,
    pageRangeTimer: null,
    previewPage: 0,
    prefetchedPreviews: new Set(),
    isUploading: false,
    uploadXhr: null,
    hasActiveJobs: false,
    activeTab: 'file',
    notePreviewPage: 0,
    noteTotalPages: 0,
    notePreviewTimer: null,
    notePreviewAbort: null,
    notePreviewCache: new Map(),
    noteComposing: false,
    jobsTimer: null,
    printersTimer: null,
    tunnelPollTimer: null,
    activeToastEl: null,
    activeToastTimer: null,
    lastInteractEl: null,
    isLocalhost: false,
    hostStatus: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ==================== 工具函数 ====================

  // 自动记录用户最近操作的交互控件，确保所有提示均出现在操作位置附近
  document.addEventListener('pointerdown', (e) => {
    const target = e.target && e.target.closest
      ? e.target.closest('button, .toggle-switch, label, input, select, a, .drop-zone')
      : null;
    if (target) state.lastInteractEl = target;
  }, true);

  function toast(msg, type = 'info', anchorEl = null) {
    if (state.activeToastTimer) {
      clearTimeout(state.activeToastTimer);
      state.activeToastTimer = null;
    }
    if (state.activeToastEl) {
      state.activeToastEl.remove();
      state.activeToastEl = null;
    }

    const el = document.createElement('div');
    el.className = `anchor-toast ${type}`;
    el.setAttribute('role', 'status');
    el.textContent = msg;
    el.style.visibility = 'hidden';
    document.body.appendChild(el);

    const anchor = (anchorEl && anchorEl.isConnected && anchorEl.getBoundingClientRect().width > 0)
      ? anchorEl
      : (state.lastInteractEl && state.lastInteractEl.isConnected && state.lastInteractEl.getBoundingClientRect().width > 0
        ? state.lastInteractEl
        : null);

    const margin = 12;
    const gap = 10;
    const tipRect = el.getBoundingClientRect();

    if (anchor) {
      const rect = anchor.getBoundingClientRect();
      const anchorCenterX = rect.left + rect.width / 2;
      let left = anchorCenterX - tipRect.width / 2;
      left = Math.max(margin, Math.min(left, window.innerWidth - tipRect.width - margin));

      // 优先显示在操作控件正上方；上方空间不足或位于顶栏时自动翻转到正下方
      const preferBottom = rect.top < tipRect.height + gap + 18;
      let top;
      if (preferBottom) {
        top = Math.min(window.innerHeight - tipRect.height - margin, rect.bottom + gap);
        el.classList.add('pos-bottom');
      } else {
        top = Math.max(margin, rect.top - tipRect.height - gap);
        el.classList.add('pos-top');
      }

      const arrowX = Math.max(14, Math.min(tipRect.width - 14, anchorCenterX - left));
      el.style.setProperty('--arrow-left', `${arrowX}px`);
      el.style.left = `${left}px`;
      el.style.top = `${top}px`;
    } else {
      // 无具体操作控件时居中轻浮在页面顶部，不靠右上角
      el.style.left = `${Math.max(margin, (window.innerWidth - tipRect.width) / 2)}px`;
      el.style.top = '72px';
    }

    el.style.visibility = 'visible';
    state.activeToastEl = el;

    const duration = type === 'error' ? 3200 : 2200;
    state.activeToastTimer = setTimeout(() => {
      if (state.activeToastEl === el) {
        el.classList.add('fade-out');
        setTimeout(() => {
          el.remove();
          if (state.activeToastEl === el) state.activeToastEl = null;
        }, 180);
      }
    }, duration);
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function copyText(text, okMsg = '已复制到剪贴板', anchorEl = null) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => toast(okMsg, 'success', anchorEl),
        () => toast('复制失败，请手动选中复制', 'error', anchorEl)
      );
      return;
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      toast(okMsg, 'success', anchorEl);
    } catch (_) {
      toast('复制失败，请手动选中复制', 'error', anchorEl);
    }
    ta.remove();
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, options);
    if (res.status === 401) {
      $('#login-overlay').classList.remove('hidden');
      throw new Error('需要输入访问密码');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `请求失败 (${res.status})`);
    }
    return data;
  }

  // ==================== 初始化与鉴权 ====================

  async function checkAuthAndBoot() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }

    try {
      // 单次合并请求完成首屏鉴权与全量初始化，减少公网多轮往返延迟
      const boot = await fetch('/api/bootstrap').then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      });
      const auth = boot.auth || {};
      applyLocalhostVisibility(Boolean(auth.is_localhost));
      if (auth.pin_enabled && !auth.authenticated) {
        $('#login-overlay').classList.remove('hidden');
        return;
      }
      $('#login-overlay').classList.add('hidden');
      if (boot.system_info) applySystemInfo(boot.system_info);
      if (boot.printers) applyPrinters(boot.printers);
      if (boot.settings) applySettings(boot.settings);
      if (Array.isArray(boot.jobs)) applyJobs(boot.jobs);
      if (boot.host_status) applyHostStatus(boot.host_status);
      applyHashRoute();
      startAutoRefresh();
    } catch (_) {
      toast('连接打印服务失败，请确认主机已启动 ForinPrint', 'error');
    }
  }

  function applyLocalhostVisibility(isLocal) {
    state.isLocalhost = Boolean(isLocal);
    const settingsBtn = $('#tab-btn-settings');
    const settingsPanel = $('#tab-settings');
    const tabbar = $('#tabbar-inner');
    if (settingsBtn) settingsBtn.classList.toggle('hidden', !state.isLocalhost);
    if (tabbar) tabbar.classList.toggle('remote-tabs', !state.isLocalhost);
    if (!state.isLocalhost && settingsPanel && settingsPanel.classList.contains('active')) {
      switchTab('file');
    }
  }

  function switchTab(target) {
    if (target === 'settings' && !state.isLocalhost) {
      target = 'file';
    }
    state.activeTab = target;
    $$('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === target));
    $$('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${target}`));
    if (target === 'queue') loadJobs().catch(() => {});
    if (target === 'settings' && state.isLocalhost) {
      loadSystemInfo().catch(() => {});
      loadHostStatus().catch(() => {});
    }
    startAutoRefresh();
  }

  function applyHashRoute() {
    const h = (window.location.hash || '').replace('#', '').trim();
    const allowed = state.isLocalhost ? ['file', 'note', 'queue', 'settings'] : ['file', 'note', 'queue'];
    if (allowed.includes(h)) {
      switchTab(h);
    } else if (h === 'settings' && !state.isLocalhost) {
      switchTab('file');
    }
  }

  window.addEventListener('hashchange', applyHashRoute);

  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const pin = $('#login-pin').value.trim();
    $('#login-error').classList.add('hidden');
    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || '密码错误');
      }
      $('#login-pin').value = '';
      $('#login-overlay').classList.add('hidden');
      toast('验证成功', 'success');
      await loadAllData();
      startAutoRefresh();
    } catch (err) {
      $('#login-error').textContent = err.message;
      $('#login-error').classList.remove('hidden');
    }
  });

  // ==================== 加载系统、本机控制、打印机、设置与任务 ====================

  async function loadAllData() {
    const tasks = [loadSystemInfo(), loadPrinters(), loadSettings(), loadJobs()];
    if (state.isLocalhost) {
      tasks.push(loadHostStatus());
    }
    await Promise.all(tasks);
  }

  function applySystemInfo(info) {
    applyLocalhostVisibility(Boolean(info.is_localhost));
    state.hasOfficeConverter = Boolean(info.has_office_converter);
    $('#host-subtitle').textContent = `${info.hostname} · ${info.os}`;
    if (!state.isLocalhost) {
      return;
    }
    const qrUrl = `/api/qrcode?url=${encodeURIComponent(info.primary_url || '')}`;
    const qrImg = $('#qr-image');
    if (qrImg && qrImg.dataset.lastUrl !== qrUrl) {
      qrImg.dataset.lastUrl = qrUrl;
      qrImg.src = qrUrl;
    }

    const urlList = $('#access-urls');
    urlList.innerHTML = '';
    const urls = [];
    if (info.public_url) {
      urls.push({ label: '公网地址', url: info.public_url });
    }
    (info.lan_urls || []).forEach((u, idx) => {
      urls.push({ label: idx === 0 ? '局域网地址' : `备用地址 ${idx}`, url: u });
    });

    urls.forEach((item) => {
      const row = document.createElement('div');
      row.className = 'url-row';
      row.innerHTML = `
        <div><strong>${escapeHtml(item.label)}：</strong><span>${escapeHtml(item.url)}</span></div>
        <button type="button" class="btn btn-ghost btn-sm">复制</button>
      `;
      const copyBtn = row.querySelector('button');
      copyBtn.addEventListener('click', () => copyText(item.url, '已复制访问链接', copyBtn));
      urlList.appendChild(row);
    });
  }

  async function loadSystemInfo() {
    const info = await apiFetch('/api/system/info');
    applySystemInfo(info);
  }

  function setSwitchPending(inputEl, pending) {
    if (!inputEl) return;
    inputEl.disabled = Boolean(pending);
    const wrap = inputEl.closest('.toggle-switch');
    if (wrap) {
      wrap.classList.toggle('is-pending', Boolean(pending));
      wrap.setAttribute('aria-busy', pending ? 'true' : 'false');
    }
  }

  function stopTunnelPolling() {
    if (state.tunnelPollTimer) {
      clearInterval(state.tunnelPollTimer);
      state.tunnelPollTimer = null;
    }
  }

  function startTunnelPolling() {
    if (state.tunnelPollTimer) return;
    state.tunnelPollTimer = setInterval(async () => {
      if (!state.isLocalhost) {
        stopTunnelPolling();
        return;
      }
      await loadHostStatus();
      const t = state.hostStatus && state.hostStatus.tunnel;
      if (!t || !t.starting) {
        stopTunnelPolling();
        loadSystemInfo().catch(() => {});
      }
    }, 1200);
  }

  function applyHostStatus(st) {
    const hadPrevStatus = Boolean(state.hostStatus);
    const prevUrl = state.hostStatus && state.hostStatus.tunnel ? state.hostStatus.tunnel.url : '';
    state.hostStatus = st;
    const isWin = Boolean(st.is_windows);
    $('#host-control-card').classList.remove('hidden');

    const tileFw = $('#tile-firewall');
    const tileAs = $('#tile-autostart');
    const btnDataDir = $('#btn-open-data-dir');
    if (tileFw) tileFw.classList.toggle('hidden', !isWin);
    if (tileAs) tileAs.classList.toggle('hidden', !isWin);
    if (btnDataDir) btnDataDir.classList.toggle('hidden', !isWin);

    if (!isWin) {
      $('#firewall-banner').classList.add('hidden');
    } else {
      // 顶部防火墙未放行提醒横幅（仅系统防火墙已开启且尚未放行时展示）
      $('#banner-port').textContent = String(st.port || 8899);
      $('#firewall-banner').classList.toggle('hidden', Boolean(st.firewall_allowed));

      // 1. 防火墙放行开关
      const fwSwitch = $('#switch-firewall');
      const fwDesc = $('#fw-desc');
      if (fwSwitch && !fwSwitch.disabled) {
        fwSwitch.checked = Boolean(st.firewall_switch);
      }
      if (st.firewall_enabled === false) {
        fwDesc.textContent = st.firewall_switch
          ? '已开启；当前系统防火墙已关闭，无需额外放行'
          : '系统防火墙当前已关闭（无需额外放行）';
      } else if (st.firewall_allowed) {
        fwDesc.textContent = `已放行 TCP ${st.port} 端口，局域网设备可正常访问`;
      } else {
        fwDesc.textContent = `系统防火墙已开启，打开开关将在后台自动放行 TCP ${st.port} 端口`;
      }

      // 2. 开机自启动开关
      const asSwitch = $('#switch-autostart');
      const asDesc = $('#autostart-desc');
      if (asSwitch && !asSwitch.disabled) {
        asSwitch.checked = Boolean(st.autostart_enabled);
      }
      asDesc.textContent = st.autostart_enabled
        ? '已开启，开机后将在系统托盘静默运行'
        : '开机后自动在右下角系统托盘静默运行，不弹黑框';
    }

    // 3. 开启公网穿透开关（Windows 与 Linux/Armbian 均支持）
    const t = st.tunnel || {};
    const tSwitch = $('#switch-tunnel');
    const tDesc = $('#tunnel-desc');
    const tunnelPending = (t.phase === 'downloading' || t.phase === 'starting') && !t.error;

    if (tSwitch) {
      if (tunnelPending) {
        tSwitch.checked = true;
        setSwitchPending(tSwitch, true);
      } else {
        setSwitchPending(tSwitch, false);
        tSwitch.checked = Boolean(t.enabled);
      }
    }

    if (t.phase === 'downloading') {
      const pct = t.progress > 0 ? ` (${t.progress}%)` : '';
      tDesc.textContent = `正在后台自动准备穿透组件${pct}，完成后自动连接...`;
      startTunnelPolling();
    } else if (t.phase === 'starting') {
      tDesc.textContent = t.error || '正在后台建立公网隧道，请稍候...';
      startTunnelPolling();
    } else if (t.phase === 'running') {
      tDesc.textContent = t.mode === 'named'
        ? '固定隧道已连接，下方二维码与公网链接已就绪'
        : '已开启，下方二维码与公网链接已自动更新';
      stopTunnelPolling();
      if (hadPrevStatus && prevUrl !== t.url) {
        loadSystemInfo().catch(() => {});
      }
    } else if (t.phase === 'error' && t.error) {
      tDesc.textContent = t.error;
      stopTunnelPolling();
    } else {
      tDesc.textContent = '开启后生成公网链接，实现远程打印';
      stopTunnelPolling();
    }
  }

  async function loadHostStatus() {
    if (!state.isLocalhost) return;
    try {
      const st = await apiFetch('/api/system/host-status');
      applyHostStatus(st);
    } catch (_) {
      $('#host-control-card').classList.add('hidden');
      stopTunnelPolling();
    }
  }

  async function setFirewallEnabled(enabled, anchorEl = null) {
    const fwSwitch = $('#switch-firewall');
    const bannerBtn = $('#btn-banner-firewall');
    const tipAnchor = anchorEl || (fwSwitch ? fwSwitch.closest('.toggle-switch') : bannerBtn);
    setSwitchPending(fwSwitch, true);
    if (bannerBtn) bannerBtn.disabled = true;
    try {
      const res = await apiFetch('/api/system/firewall', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      toast(res.message || (enabled ? '已开启防火墙放行' : '已关闭防火墙放行'), 'success', tipAnchor);
    } catch (err) {
      toast(err.message, 'error', tipAnchor);
    } finally {
      setSwitchPending(fwSwitch, false);
      if (bannerBtn) bannerBtn.disabled = false;
      await loadHostStatus().catch(() => {});
    }
  }

  $('#btn-banner-firewall').addEventListener('click', (e) => setFirewallEnabled(true, e.currentTarget));

  $('#switch-firewall').addEventListener('change', (e) => {
    setFirewallEnabled(Boolean(e.target.checked), e.target.closest('.toggle-switch'));
  });

  $('#switch-autostart').addEventListener('change', async (e) => {
    const sw = e.target;
    const anchor = sw.closest('.toggle-switch');
    const enabled = Boolean(sw.checked);
    setSwitchPending(sw, true);
    try {
      const res = await apiFetch('/api/system/autostart', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      toast(res.autostart_enabled ? '已开启开机自启动' : '已关闭开机自启动', 'success', anchor);
    } catch (err) {
      toast(err.message, 'error', anchor);
    } finally {
      setSwitchPending(sw, false);
      await loadHostStatus().catch(() => {});
    }
  });

  $('#btn-open-data-dir').addEventListener('click', async (e) => {
    try {
      await apiFetch('/api/system/open-data-dir', { method: 'POST' });
    } catch (err) {
      toast(err.message, 'error', e.currentTarget);
    }
  });

  $('#switch-tunnel').addEventListener('change', async (e) => {
    const sw = e.target;
    const anchor = sw.closest('.toggle-switch');
    const enabled = Boolean(sw.checked);
    setSwitchPending(sw, true);
    let keepPending = false;
    try {
      const res = await apiFetch('/api/system/tunnel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      const t = res.tunnel || {};
      if (enabled) {
        if (t.phase === 'running') {
          toast('公网穿透已开启，二维码已自动更新', 'success', anchor);
        } else if (t.phase === 'downloading' || t.phase === 'starting') {
          keepPending = true;
          toast('正在后台自动准备并启动公网穿透...', 'info', anchor);
          startTunnelPolling();
        }
      } else {
        stopTunnelPolling();
        toast('已关闭公网穿透', 'success', anchor);
      }
      await Promise.all([loadHostStatus(), loadSystemInfo()]);
    } catch (err) {
      toast(err.message, 'error', anchor);
      await loadHostStatus().catch(() => {});
    } finally {
      if (!keepPending) {
        setSwitchPending(sw, false);
      }
    }
  });

  function applyPrinters(data) {
    state.printers = data.printers || [];
    state.defaultPrinter = data.default_printer || '';

    const selects = ['#file-printer', '#note-printer', '#set-default-printer'];
    selects.forEach((sel) => {
      const el = $(sel);
      const prev = el.value;
      el.innerHTML = '';
      if (state.printers.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = '未检测到打印机';
        el.appendChild(opt);
        syncEnhancedSelect(el);
        return;
      }
      state.printers.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.name;
        const tag = p.is_default ? ' [默认]' : '';
        const stSuffix = p.status_level && p.status_level !== 'ready' ? ` (${p.status_text})` : '';
        opt.textContent = `${p.name}${tag}${stSuffix}`;
        el.appendChild(opt);
      });
      if (prev && state.printers.some((p) => p.name === prev)) {
        el.value = prev;
      } else if (state.defaultPrinter) {
        el.value = state.defaultPrinter;
      }
      syncEnhancedSelect(el);
    });

    // 仅检测到 1 台打印机时隐藏“目标打印机”下拉框，减少冗余占用；多于 1 台时自动恢复显示
    const hideSinglePrinter = state.printers.length === 1;
    const filePrinterGroup = $('#file-printer-group');
    const notePrinterGroup = $('#note-printer-group');
    const noteMetaRow = $('#note-meta-row');
    if (filePrinterGroup) filePrinterGroup.classList.toggle('hidden', hideSinglePrinter);
    if (notePrinterGroup) notePrinterGroup.classList.toggle('hidden', hideSinglePrinter);
    if (noteMetaRow) noteMetaRow.classList.toggle('single-col', hideSinglePrinter);

    const curFilePrinter = $('#file-printer').value || state.defaultPrinter;
    const curNotePrinter = $('#note-printer').value || state.defaultPrinter;
    const curSettingsPrinter = $('#set-default-printer').value || state.defaultPrinter;
    syncFilePrinterCapabilities(curFilePrinter !== state.lastFilePrinter);
    syncNotePrinterCapabilities(curNotePrinter !== state.lastNotePrinter);
    syncSettingsPrinterCapabilities(curSettingsPrinter !== state.lastSettingsPrinter);
    updatePrinterBadge();
  }

  // ==================== 打印机能力自适应与分组选择器 ====================

  function getDefaultCapsFallback() {
    return {
      supports_color: false,
      default_color: 'gray',
      supports_duplex: false,
      duplex_options: [{ id: 'one-sided', label: '单面打印' }],
      paper_sizes: [
        { id: 'A4', short: 'A4', label: 'A4 (210×297mm)', group: '常用纸张', width_mm: 210, height_mm: 297 },
      ],
      default_paper_size: 'A4',
      media_types: [
        { id: 'Plain', label: '普通纸', group: '常规纸张' },
      ],
      default_media_type: 'Plain',
      resolutions: [
        { id: '300x300', label: '300×300 DPI（快速）', dpi_x: 300, dpi_y: 300, is_default: false },
        { id: '600x600', label: '600×600 DPI（标准高清 · 默认）', dpi_x: 600, dpi_y: 600, is_default: true },
      ],
      default_resolution: '600x600',
    };
  }

  function getPrinterCaps(printerName) {
    const p = state.printers.find((x) => x.name === printerName) || state.printers[0];
    if (p && p.capabilities && Array.isArray(p.capabilities.paper_sizes) && p.capabilities.paper_sizes.length > 0) {
      return p.capabilities;
    }
    return getDefaultCapsFallback();
  }

  function getPaperItem(printerName, paperId) {
    const caps = getPrinterCaps(printerName);
    return (
      caps.paper_sizes.find((x) => x.id === paperId) ||
      caps.paper_sizes.find((x) => x.id === caps.default_paper_size) ||
      caps.paper_sizes[0]
    );
  }

  function resolutionToDpi(resId) {
    const m = String(resId || '').match(/(\d+)\s*[xX×]\s*(\d+)/);
    if (m) {
      const hi = Math.max(parseInt(m[1], 10), parseInt(m[2], 10));
      if (hi >= 1200) return 600;
      if (hi >= 300) return 300;
      return 150;
    }
    return 300;
  }

  function pickPreferredResolution(caps, preferredRes = '') {
    const list = (caps && Array.isArray(caps.resolutions) && caps.resolutions.length > 0)
      ? caps.resolutions
      : getDefaultCapsFallback().resolutions;
    const target = String(preferredRes || '').trim();
    if (target) {
      const hit = list.find((r) => r.id === target);
      if (hit) return hit.id;
    }
    return (caps && caps.default_resolution) || list[0].id;
  }

  function getSelectedEffectiveDpi() {
    const resId = $('#file-resolution') ? $('#file-resolution').value : '';
    return String(resolutionToDpi(resId));
  }

  function isFileGrayscaleSelected() {
    const printerName = $('#file-printer').value || state.defaultPrinter;
    const caps = getPrinterCaps(printerName);
    if (!caps.supports_color) return true;
    return ($('#file-color-mode') ? $('#file-color-mode').value : 'color') === 'gray';
  }

  let pickerBackdropEl = null;

  function ensurePickerBackdrop() {
    if (!pickerBackdropEl) {
      pickerBackdropEl = document.createElement('div');
      pickerBackdropEl.className = 'picker-backdrop hidden';
      pickerBackdropEl.addEventListener('click', (e) => {
        e.stopPropagation();
        closeAllPickers();
      });
      document.body.appendChild(pickerBackdropEl);
    }
    return pickerBackdropEl;
  }

  function ensureSheetHeader(triggerEl, popEl) {
    let header = popEl.querySelector('.picker-sheet-header');
    if (!header) {
      header = document.createElement('div');
      header.className = 'picker-sheet-header';
      const titleSpan = document.createElement('span');
      const closeBtn = document.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'picker-sheet-close';
      closeBtn.setAttribute('aria-label', '关闭');
      closeBtn.textContent = '×';
      closeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        closeAllPickers();
      });
      header.appendChild(titleSpan);
      header.appendChild(closeBtn);
      popEl.insertBefore(header, popEl.firstChild);
    }
    const groupEl = triggerEl ? triggerEl.closest('.form-group') : null;
    const labelEl = groupEl ? groupEl.querySelector('label') : null;
    const labelText = labelEl ? labelEl.textContent.trim() : '请选择';
    header.firstChild.textContent = labelText;
  }

  function closeAllPickers() {
    $$('.picker-popover').forEach((pop) => {
      pop.classList.add('hidden');
      pop.classList.remove('open-up', 'open-sheet');
    });
    $$('.picker-trigger').forEach((btn) => btn.setAttribute('aria-expanded', 'false'));
    if (pickerBackdropEl) pickerBackdropEl.classList.add('hidden');
  }

  function positionPopoverSmart(triggerEl, popEl) {
    if (!triggerEl || !popEl) return;
    const listEl = popEl.querySelector('.picker-list');

    // 先重置为默认向下测量所需高度
    popEl.classList.remove('open-up', 'open-sheet');
    if (pickerBackdropEl) pickerBackdropEl.classList.add('hidden');
    if (listEl) listEl.style.maxHeight = '260px';

    const viewH = (window.visualViewport && window.visualViewport.height) || window.innerHeight;
    const rect = triggerEl.getBoundingClientRect();
    const headerH = ($('.topbar') && $('.topbar').offsetHeight) ? $('.topbar').offsetHeight : 58;
    const spaceBelow = Math.max(0, viewH - rect.bottom - 14);
    const spaceAbove = Math.max(0, rect.top - headerH - 12);
    const desiredH = Math.min(276, popEl.scrollHeight || 276);

    // 三级自适应：1) 下方够用向下展开；2) 下方不够但上方够用向上展开；3) 上下都不够（如卡在视口正中/横屏）自动升格为底部抽屉/居中浮层
    const minComfortH = Math.min(desiredH, 180);
    if (Math.max(spaceBelow, spaceAbove) < minComfortH) {
      ensureSheetHeader(triggerEl, popEl);
      popEl.classList.add('open-sheet');
      ensurePickerBackdrop().classList.remove('hidden');
      return;
    }

    const openUp = spaceBelow < desiredH && spaceAbove > spaceBelow;
    popEl.classList.toggle('open-up', openUp);

    const avail = openUp ? spaceAbove : spaceBelow;
    if (listEl) {
      const listMax = Math.max(120, Math.min(260, avail - 14));
      listEl.style.maxHeight = `${listMax}px`;
    }
  }

  // ==================== 全站统一自定义下拉增强器（所有 <select> 共用一致 UI 与智能上下翻转） ====================

  const enhancedSelectMap = new WeakMap();

  function syncEnhancedSelect(sel) {
    if (!sel) return;
    const meta = enhancedSelectMap.get(sel);
    if (!meta) return;
    const { lblEl, listEl } = meta;
    const opts = Array.from(sel.options || []);
    const selectedOpt = opts.find((o) => o.value === sel.value) || opts[0];
    lblEl.textContent = selectedOpt ? selectedOpt.textContent : '';

    listEl.innerHTML = opts.map((o) => {
      const active = o.value === sel.value;
      return `<button type="button" class="picker-item${active ? ' active' : ''}" data-sel-val="${escapeHtml(o.value)}">
        <span class="picker-item-text">${escapeHtml(o.textContent)}</span>
        ${active ? '<span>✓</span>' : ''}
      </button>`;
    }).join('');

    listEl.querySelectorAll('.picker-item').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const nextVal = btn.dataset.selVal;
        if (sel.value !== nextVal) {
          sel.value = nextVal;
          sel.dispatchEvent(new Event('input', { bubbles: true }));
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        }
        syncEnhancedSelect(sel);
        closeAllPickers();
      });
    });
  }

  function enhanceAllSelects() {
    $$('select').forEach((sel) => {
      if (enhancedSelectMap.has(sel)) {
        syncEnhancedSelect(sel);
        return;
      }
      const wrap = document.createElement('div');
      wrap.className = 'picker-root select-picker-wrap';
      sel.parentNode.insertBefore(wrap, sel);
      wrap.appendChild(sel);
      sel.classList.add('select-enhanced-native');

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'picker-trigger';
      btn.setAttribute('aria-expanded', 'false');
      const lbl = document.createElement('span');
      lbl.className = 'picker-trigger-text';
      const arrow = document.createElement('span');
      arrow.className = 'picker-arrow';
      btn.appendChild(lbl);
      btn.appendChild(arrow);

      const pop = document.createElement('div');
      pop.className = 'picker-popover hidden';
      const list = document.createElement('div');
      list.className = 'picker-list';
      pop.appendChild(list);

      wrap.appendChild(btn);
      wrap.appendChild(pop);

      enhancedSelectMap.set(sel, { btnEl: btn, lblEl: lbl, popEl: pop, listEl: list });

      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const willOpen = pop.classList.contains('hidden');
        closeAllPickers();
        if (willOpen) {
          syncEnhancedSelect(sel);
          pop.classList.remove('hidden');
          btn.setAttribute('aria-expanded', 'true');
          positionPopoverSmart(btn, pop);
        }
      });
      pop.addEventListener('click', (e) => e.stopPropagation());
      sel.addEventListener('change', () => syncEnhancedSelect(sel));

      syncEnhancedSelect(sel);
    });
  }

  function renderGroupedPickerList(listEl, items, currentId, onSelect) {
    if (!listEl) return;
    const groups = [];
    const groupMap = new Map();
    items.forEach((it) => {
      const gName = it.group || '其他';
      if (!groupMap.has(gName)) {
        const arr = [];
        groupMap.set(gName, arr);
        groups.push({ name: gName, items: arr });
      }
      groupMap.get(gName).push(it);
    });

    if (groups.length === 0) {
      listEl.innerHTML = '<div class="picker-empty">暂无可选项</div>';
      return;
    }

    listEl.innerHTML = groups.map((g) => `
      <div class="picker-group">
        ${groups.length > 1 ? `<div class="picker-group-title">${escapeHtml(g.name)}</div>` : ''}
        ${g.items.map((it) => {
          const active = it.id === currentId;
          return `<button type="button" class="picker-item${active ? ' active' : ''}" data-pick-id="${escapeHtml(it.id)}">
            <span class="picker-item-text">${escapeHtml(it.label)}</span>
            ${active ? '<span>✓</span>' : ''}
          </button>`;
        }).join('')}
      </div>
    `).join('');

    listEl.querySelectorAll('.picker-item').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        onSelect(btn.dataset.pickId);
        closeAllPickers();
      });
    });
  }

  function refreshPickerViews() {
    const filePrinter = $('#file-printer').value || state.defaultPrinter;
    const fileCaps = getPrinterCaps(filePrinter);
    const fPaper = getPaperItem(filePrinter, state.filePaperId);
    const fMedia = fileCaps.media_types.find((x) => x.id === state.fileMediaId) || fileCaps.media_types[0];
    if ($('#lbl-file-paper') && fPaper) $('#lbl-file-paper').textContent = fPaper.label;
    if ($('#lbl-file-media') && fMedia) $('#lbl-file-media').textContent = fMedia.label;

    renderGroupedPickerList(
      $('#list-file-paper'),
      fileCaps.paper_sizes,
      state.filePaperId,
      (id) => {
        state.filePaperId = id;
        refreshPickerViews();
        syncMarginPreview();
      }
    );
    renderGroupedPickerList(
      $('#list-file-media'),
      fileCaps.media_types,
      state.fileMediaId,
      (id) => {
        state.fileMediaId = id;
        refreshPickerViews();
      }
    );

    const notePrinter = $('#note-printer').value || state.defaultPrinter;
    const noteCaps = getPrinterCaps(notePrinter);
    const nPaper = getPaperItem(notePrinter, state.notePaperId);
    const nMedia = noteCaps.media_types.find((x) => x.id === state.noteMediaId) || noteCaps.media_types[0];
    if ($('#lbl-note-paper') && nPaper) $('#lbl-note-paper').textContent = nPaper.label;
    if ($('#lbl-note-media') && nMedia) $('#lbl-note-media').textContent = nMedia.label;

    renderGroupedPickerList(
      $('#list-note-paper'),
      noteCaps.paper_sizes,
      state.notePaperId,
      (id) => {
        if (state.notePaperId === id) return;
        state.notePaperId = id;
        refreshPickerViews();
        updateNotePaperAspect();
        if (hasNoteContent()) {
          scheduleNotePreview(true);
        }
      }
    );
    renderGroupedPickerList(
      $('#list-note-media'),
      noteCaps.media_types,
      state.noteMediaId,
      (id) => {
        state.noteMediaId = id;
        refreshPickerViews();
      }
    );
  }

  function syncFilePrinterCapabilities(resetToDefault = false) {
    const printerName = $('#file-printer').value || state.defaultPrinter;
    const caps = getPrinterCaps(printerName);
    state.lastFilePrinter = printerName;

    if (resetToDefault || !caps.paper_sizes.some((x) => x.id === state.filePaperId)) {
      state.filePaperId = caps.default_paper_size || caps.paper_sizes[0].id;
    }
    if (resetToDefault || !caps.media_types.some((x) => x.id === state.fileMediaId)) {
      state.fileMediaId = caps.default_media_type || caps.media_types[0].id;
    }

    const resSel = $('#file-resolution');
    if (resSel) {
      const prevRes = resSel.value;
      resSel.innerHTML = caps.resolutions
        .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.label)}</option>`)
        .join('');
      if (!resetToDefault && prevRes && caps.resolutions.some((r) => r.id === prevRes)) {
        resSel.value = prevRes;
      } else {
        resSel.value = pickPreferredResolution(caps, state.defaultResolutionSetting);
      }
      state.fileResolution = resSel.value;
      syncEnhancedSelect(resSel);
    }

    const colorGroup = $('#file-color-group');
    const colorSel = $('#file-color-mode');
    if (colorGroup && colorSel) {
      colorGroup.classList.toggle('hidden', !caps.supports_color);
      if (caps.supports_color) {
        if (resetToDefault) {
          colorSel.value = state.settingsLoaded
            ? (state.defaultGrayscaleSetting ? 'gray' : 'color')
            : (caps.default_color || 'color');
        }
        state.fileColorMode = colorSel.value;
      } else {
        state.fileColorMode = 'gray';
      }
      syncEnhancedSelect(colorSel);
    }

    const dupGroup = $('#file-duplex-group');
    const dupSel = $('#file-duplex');
    if (dupGroup && dupSel) {
      dupGroup.classList.toggle('hidden', !caps.supports_duplex);
      if (caps.supports_duplex) {
        const prevDup = dupSel.value;
        dupSel.innerHTML = (caps.duplex_options || [])
          .map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label)}</option>`)
          .join('');
        dupSel.value = (!resetToDefault && prevDup && caps.duplex_options.some((d) => d.id === prevDup))
          ? prevDup
          : 'one-sided';
        state.fileDuplex = dupSel.value;
      } else {
        state.fileDuplex = 'one-sided';
      }
      syncEnhancedSelect(dupSel);
    }

    const advRow = $('#file-advanced-row');
    if (advRow) {
      advRow.classList.toggle('single-col', !caps.supports_color);
    }

    refreshPickerViews();
    syncMarginPreview();
  }

  function syncNotePrinterCapabilities(resetToDefault = false) {
    const printerName = $('#note-printer').value || state.defaultPrinter;
    const caps = getPrinterCaps(printerName);
    state.lastNotePrinter = printerName;

    if (resetToDefault || !caps.paper_sizes.some((x) => x.id === state.notePaperId)) {
      state.notePaperId = caps.default_paper_size || caps.paper_sizes[0].id;
    }
    if (resetToDefault || !caps.media_types.some((x) => x.id === state.noteMediaId)) {
      state.noteMediaId = caps.default_media_type || caps.media_types[0].id;
    }

    const resSel = $('#note-resolution');
    if (resSel) {
      const prevRes = resSel.value;
      resSel.innerHTML = caps.resolutions
        .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.label)}</option>`)
        .join('');
      if (!resetToDefault && prevRes && caps.resolutions.some((r) => r.id === prevRes)) {
        resSel.value = prevRes;
      } else {
        resSel.value = pickPreferredResolution(caps, state.defaultResolutionSetting);
      }
      state.noteResolution = resSel.value;
      syncEnhancedSelect(resSel);
    }

    const dupGroup = $('#note-duplex-group');
    const dupSel = $('#note-duplex');
    const extraRow = $('#note-extra-row');
    if (dupGroup && dupSel) {
      dupGroup.classList.toggle('hidden', !caps.supports_duplex);
      if (caps.supports_duplex) {
        const prevDup = dupSel.value;
        dupSel.innerHTML = (caps.duplex_options || [])
          .map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label)}</option>`)
          .join('');
        dupSel.value = (!resetToDefault && prevDup && caps.duplex_options.some((d) => d.id === prevDup))
          ? prevDup
          : 'one-sided';
        state.noteDuplex = dupSel.value;
      } else {
        state.noteDuplex = 'one-sided';
      }
      syncEnhancedSelect(dupSel);
    }
    if (extraRow) {
      extraRow.classList.toggle('single-col', !caps.supports_duplex);
    }

    refreshPickerViews();
    updateNotePaperAspect();
  }

  function syncSettingsPrinterCapabilities(resetToDefault = false) {
    const printerSel = $('#set-default-printer');
    const printerName = (printerSel && printerSel.value) || state.defaultPrinter;
    const caps = getPrinterCaps(printerName);
    state.lastSettingsPrinter = printerName;

    const resSel = $('#set-default-resolution');
    if (resSel) {
      const prevRes = resSel.value;
      resSel.innerHTML = caps.resolutions
        .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.label)}</option>`)
        .join('');
      if (!resetToDefault && prevRes && caps.resolutions.some((r) => r.id === prevRes)) {
        resSel.value = prevRes;
      } else {
        resSel.value = pickPreferredResolution(caps, state.defaultResolutionSetting);
      }
      syncEnhancedSelect(resSel);
    }

    const grayGroup = $('#set-default-grayscale-group');
    const qualityRow = $('#settings-quality-row');
    if (grayGroup) {
      grayGroup.classList.toggle('hidden', !caps.supports_color);
    }
    if (qualityRow) {
      qualityRow.classList.toggle('single-col', !caps.supports_color);
    }
  }

  function updateNotePaperAspect() {
    const notePrinter = $('#note-printer').value || state.defaultPrinter;
    const pItem = getPaperItem(notePrinter, state.notePaperId);
    const sheet = $('#note-a4-sheet');
    if (sheet && pItem) {
      sheet.style.aspectRatio = `${pItem.width_mm} / ${pItem.height_mm}`;
    }
  }

  // 绑定 4 个自定义分组选择器开关
  [
    ['#btn-file-paper', '#pop-file-paper'],
    ['#btn-file-media', '#pop-file-media'],
    ['#btn-note-paper', '#pop-note-paper'],
    ['#btn-note-media', '#pop-note-media'],
  ].forEach(([btnSel, popSel]) => {
    const btn = $(btnSel);
    const pop = $(popSel);
    if (!btn || !pop) return;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const willOpen = pop.classList.contains('hidden');
      closeAllPickers();
      if (willOpen) {
        refreshPickerViews();
        pop.classList.remove('hidden');
        btn.setAttribute('aria-expanded', 'true');
        positionPopoverSmart(btn, pop);
      }
    });
    pop.addEventListener('click', (e) => e.stopPropagation());
  });

  let lastWindowWidth = window.innerWidth;
  document.addEventListener('click', closeAllPickers);
  window.addEventListener('resize', () => {
    if (Math.abs(window.innerWidth - lastWindowWidth) > 20) {
      lastWindowWidth = window.innerWidth;
      closeAllPickers();
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeAllPickers();
  });

  async function loadPrinters(force = false) {
    const data = await apiFetch(force ? '/api/printers?force=1' : '/api/printers');
    applyPrinters(data);
  }

  function updatePrinterBadge() {
    const chosenName = $('#file-printer').value || state.defaultPrinter;
    const p = state.printers.find((x) => x.name === chosenName);
    const badge = $('#printer-badge');
    const textEl = $('#printer-badge-text');
    if (!p) {
      badge.className = 'status-pill status-badge-btn pill-muted';
      textEl.textContent = '未连接打印机';
      badge.title = '未检测到可用打印机（点击立即重新检测）';
      return;
    }

    // 统一归纳为 4 种状态颜色：ready(绿) / busy(蓝) / error(橙) / offline(灰)
    // 右上角仅通过颜色与圆点区分状态，不拼接状态文字；状态文字仅在下拉列表中展示
    const level = p.status_level || (p.is_ready ? 'ready' : 'error');
    const levelClassMap = {
      ready: 'pill-ok',
      busy: 'pill-busy',
      error: 'pill-warn',
      offline: 'pill-muted',
    };
    const pillClass = levelClassMap[level] || 'pill-ok';
    const shortName = p.name.length > 26 ? `${p.name.slice(0, 26)}…` : p.name;

    badge.className = `status-pill status-badge-btn ${pillClass}`;
    textEl.textContent = shortName;
    const detail = p.status_detail || p.status_text || '就绪';
    badge.title = `${p.name} · ${detail}（自动刷新中，点击可立即检查）`;
  }

  $('#file-printer').addEventListener('change', () => {
    syncFilePrinterCapabilities(true);
    updatePrinterBadge();
  });
  $('#note-printer').addEventListener('change', () => {
    syncNotePrinterCapabilities(true);
    if (hasNoteContent()) {
      scheduleNotePreview(true);
    }
  });
  $('#set-default-printer').addEventListener('change', () => {
    syncSettingsPrinterCapabilities(true);
  });
  if ($('#file-color-mode')) {
    $('#file-color-mode').addEventListener('change', () => {
      state.fileColorMode = $('#file-color-mode').value;
      syncMarginPreview();
    });
  }
  if ($('#file-duplex')) {
    $('#file-duplex').addEventListener('change', () => {
      state.fileDuplex = $('#file-duplex').value;
      syncMarginPreview();
    });
  }
  if ($('#note-duplex')) {
    $('#note-duplex').addEventListener('change', () => {
      state.noteDuplex = $('#note-duplex').value;
      if (state.noteTotalPages > 0) {
        updateNotePreviewBadgeText(state.noteTotalPages);
      }
    });
  }

  $('#printer-badge').addEventListener('click', (e) => {
    const anchor = e.currentTarget;
    Promise.all([loadPrinters(true), loadJobs()])
      .then(() => toast('已刷新打印机与任务状态', 'success', anchor))
      .catch((err) => toast(err.message || '刷新失败', 'error', anchor));
  });

  function syncPinFieldUI(pinEnabled) {
    const enabled = Boolean(pinEnabled);
    const pinInput = $('#set-pin');
    const clearBtn = $('#btn-clear-pin');
    const statusTag = $('#pin-status-tag');
    if (statusTag) {
      statusTag.textContent = enabled ? '（当前已开启密码保护）' : '（当前未设置密码）';
    }
    if (pinInput) {
      pinInput.classList.toggle('hidden', enabled);
      if (enabled) pinInput.value = '';
    }
    if (clearBtn) {
      clearBtn.classList.toggle('hidden', !enabled);
    }
  }

  function applySettings(s, forceSyncForms = false) {
    const firstLoad = !state.settingsLoaded;
    const prevRes = state.defaultResolutionSetting;
    const prevGray = state.defaultGrayscaleSetting;
    state.defaultResolutionSetting = (s.default_resolution || '').trim();
    state.defaultGrayscaleSetting = Boolean(s.default_grayscale);
    state.settingsLoaded = true;

    $('#set-default-grayscale').checked = Boolean(s.default_grayscale);
    $('#set-default-printer').value = s.default_printer || state.defaultPrinter;
    syncEnhancedSelect($('#set-default-printer'));
    syncSettingsPrinterCapabilities(true);

    if (
      firstLoad ||
      forceSyncForms ||
      prevRes !== state.defaultResolutionSetting ||
      prevGray !== state.defaultGrayscaleSetting
    ) {
      syncFilePrinterCapabilities(true);
      syncNotePrinterCapabilities(true);
    }

    $('#set-watch-enabled').checked = Boolean(s.watch_folder_enabled);
    $('#set-watch-path').value = s.watch_folder_path || '';
    $('#set-public-url').value = s.public_url || '';
    syncPinFieldUI(s.pin_enabled);
    const cfTag = $('#cf-token-status-tag');
    if (cfTag) cfTag.textContent = s.cloudflared_token_set ? '（已配置固定隧道）' : '（未配置）';

    // 默认纸张边距为无边距 (0mm)，当用户选择图片时会自动切换为 10mm
    if (!state.uploadedFile) {
      setUniformMargins(0);
    }
  }

  async function loadSettings() {
    const s = await apiFetch('/api/settings');
    applySettings(s);
  }

  // ==================== 标签切换 ====================

  $$('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      switchTab(target);
      if (window.location.hash !== `#${target}`) {
        history.replaceState(null, '', `#${target}`);
      }
    });
  });

  // ==================== 纸张边距预设与可视化 ====================

  function getMargins() {
    const clamp = (id) => {
      const v = parseFloat($(id).value);
      return Number.isFinite(v) ? Math.max(0, Math.min(80, v)) : 0;
    };
    return {
      top: clamp('#margin-top'),
      bottom: clamp('#margin-bottom'),
      left: clamp('#margin-left'),
      right: clamp('#margin-right'),
    };
  }

  function setUniformMargins(mm) {
    const v = String(mm);
    $('#margin-top').value = v;
    $('#margin-bottom').value = v;
    $('#margin-left').value = v;
    $('#margin-right').value = v;
    syncMarginPreview();
  }

  function resolvePreviewLandscape() {
    const orientation = $('#file-orientation') ? $('#file-orientation').value : 'auto';
    if (orientation === 'landscape') return true;
    if (orientation === 'portrait') return false;
    // 自动适配：根据当前预览页的实际宽高比决定横纸或竖纸
    const img = $('#preview-img');
    if (img && img.naturalWidth > 0 && img.naturalHeight > 0) {
      return img.naturalWidth > img.naturalHeight;
    }
    const info = state.uploadedFile;
    if (info && info.width && info.height) {
      return info.width > info.height;
    }
    return false;
  }

  function syncMarginPreview() {
    const m = getMargins();
    const isLandscape = resolvePreviewLandscape();
    const printerName = $('#file-printer').value || state.defaultPrinter;
    const caps = getPrinterCaps(printerName);
    const pItem = getPaperItem(printerName, state.filePaperId);
    const baseShort = Math.min(pItem.width_mm || 210, pItem.height_mm || 297);
    const baseLong = Math.max(pItem.width_mm || 210, pItem.height_mm || 297);
    const paperW = isLandscape ? baseLong : baseShort;
    const paperH = isLandscape ? baseShort : baseLong;

    const sheet = $('#a4-sheet');
    if (sheet) {
      sheet.classList.toggle('is-landscape', isLandscape);
      sheet.style.aspectRatio = `${paperW} / ${paperH}`;
      // CSS 中四边 padding 百分比均相对于包含块宽度计算，因此统一除以 paperW 即可精确按毫米等比缩放
      sheet.style.paddingTop = `${(m.top / paperW) * 100}%`;
      sheet.style.paddingBottom = `${(m.bottom / paperW) * 100}%`;
      sheet.style.paddingLeft = `${(m.left / paperW) * 100}%`;
      sheet.style.paddingRight = `${(m.right / paperW) * 100}%`;
    }
    const img = $('#preview-img');
    if (img) {
      img.classList.toggle('fit-fill', $('#file-fit').value === 'fill');
      img.classList.toggle('is-grayscale-preview', caps.supports_color && state.fileColorMode === 'gray');
    }
    const uniform = m.top === m.bottom && m.top === m.left && m.top === m.right;
    const dirTag = isLandscape ? '横向' : '纵向';
    const marginTag = uniform
      ? (m.top === 0 ? '无边距' : `边距 ${m.top}mm`)
      : `边距 ${m.top}/${m.right}/${m.bottom}/${m.left}mm`;
    const tagParts = [pItem.short || 'A4', dirTag, marginTag];
    if (caps.supports_duplex && state.fileDuplex && state.fileDuplex !== 'one-sided') {
      tagParts.push('双面');
    }
    $('#preview-margin-tag').textContent = tagParts.join(' · ');

    $$('.preset-btn').forEach((b) => {
      const val = parseFloat(b.dataset.margin);
      b.classList.toggle('active', uniform && val === m.top);
    });
  }

  $$('.preset-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      setUniformMargins(btn.dataset.margin);
    });
  });

  ['#margin-top', '#margin-bottom', '#margin-left', '#margin-right', '#file-fit', '#file-orientation'].forEach((sel) => {
    $(sel).addEventListener('input', syncMarginPreview);
    $(sel).addEventListener('change', syncMarginPreview);
  });

  $('#preview-img').addEventListener('load', syncMarginPreview);

  $('#btn-toggle-margins').addEventListener('click', () => {
    const box = $('#custom-margins');
    const hidden = box.classList.toggle('hidden');
    $('#btn-toggle-margins').textContent = hidden ? '自定义四边 ▾' : '收起四边 ▴';
  });

  // ==================== 文件上传与预览 ====================

  const dropZone = $('#drop-zone');
  const fileInput = $('#file-input');

  dropZone.addEventListener('click', () => fileInput.click());
  dropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropZone.classList.add('dragover');
  });
  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));
  dropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropZone.classList.remove('dragover');
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFileSelected(e.dataTransfer.files[0]);
    }
  });
  fileInput.addEventListener('change', () => {
    if (fileInput.files && fileInput.files[0]) {
      handleFileSelected(fileInput.files[0]);
    }
  });

  function isBrowserPreviewableImage(file) {
    if (!file) return false;
    const name = (file.name || '').toLowerCase();
    return /\.(jpe?g|png|webp|bmp|gif)$/.test(name);
  }

  function isPdfFile(file) {
    if (!file) return false;
    const name = (file.name || '').toLowerCase();
    return name.endsWith('.pdf') || file.type === 'application/pdf';
  }

  function isLocalDocxFile(file) {
    if (!file) return false;
    return (file.name || '').toLowerCase().endsWith('.docx');
  }

  function isLocalExcelFile(file) {
    if (!file) return false;
    return /\.(xlsx|xls)$/.test((file.name || '').toLowerCase());
  }

  function isUnsupportedLegacyOffice(file) {
    if (!file) return false;
    return /\.(doc|ppt|pptx|rtf)$/.test((file.name || '').toLowerCase());
  }

  function cleanupLocalOffice() {
    state.localOfficeRenderSeq += 1;
    state.localOfficePageCache.forEach((url) => {
      if (url && url.startsWith('blob:')) URL.revokeObjectURL(url);
    });
    state.localOfficePageCache.clear();
    state.localOfficePages = [];
    if (state.localOfficeStage) {
      state.localOfficeStage.remove();
      state.localOfficeStage = null;
    }
  }

  function revokeLocalPreviewUrl() {
    if (state.localPreviewUrl) {
      URL.revokeObjectURL(state.localPreviewUrl);
      state.localPreviewUrl = null;
    }
  }

  function cleanupLocalPdf() {
    state.localPdfRenderSeq += 1;
    state.localPdfPageCache.forEach((url) => {
      if (url && url.startsWith('blob:')) URL.revokeObjectURL(url);
    });
    state.localPdfPageCache.clear();
    if (state.localPdfDoc) {
      try { state.localPdfDoc.destroy(); } catch (_) {}
      state.localPdfDoc = null;
    }
  }

  function abortPreUpload() {
    state.preUploadSeq += 1;
    if (state.pageRangeTimer) {
      clearTimeout(state.pageRangeTimer);
      state.pageRangeTimer = null;
    }
    if (state.preUpload) {
      state.preUpload.status = 'aborted';
      if (state.preUpload.xhr) {
        try { state.preUpload.xhr.abort(); } catch (_) {}
        state.preUpload.xhr = null;
      }
      state.preUpload = null;
    }
    if (state.uploadXhr) {
      try { state.uploadXhr.abort(); } catch (_) {}
      state.uploadXhr = null;
    }
    state.isUploading = false;
  }

  function cleanupAllLocalPreviewState() {
    state.fileSessionSeq += 1;
    abortPreUpload();
    revokeLocalPreviewUrl();
    cleanupLocalPdf();
    cleanupLocalOffice();
    state.localFile = null;
    state.fullSavedName = null;
    state.fullSavedDpi = null;
    state.prefetchedPreviews.clear();
  }

  function updatePreviewFileInfo() {
    const info = state.uploadedFile;
    if (!info) return;
    const sizeText = formatBytes(info.size || (state.localFile ? state.localFile.size : 0));
    const pageDesc = info.total_pages > 0
      ? ` · 共 ${info.total_pages} 页`
      : (info.type === 'office' ? ' · 打印时自动转换' : '');
    $('#preview-fileinfo').textContent = `${sizeText}${pageDesc}`;
  }

  function loadScriptOnce(src) {
    if (scriptLoadCache.has(src)) {
      return scriptLoadCache.get(src);
    }
    const p = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src;
      s.async = true;
      s.onload = () => resolve();
      s.onerror = () => {
        scriptLoadCache.delete(src);
        reject(new Error(`加载本地引擎失败: ${src}`));
      };
      document.head.appendChild(s);
    });
    scriptLoadCache.set(src, p);
    return p;
  }

  async function ensurePdfJs() {
    if (!window.pdfjsLib) {
      await loadScriptOnce('/static/vendor/pdf.min.js');
    }
    if (!window.pdfjsLib) {
      throw new Error('PDF 预览引擎初始化失败');
    }
    window.pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdf.worker.min.js';
    return window.pdfjsLib;
  }

  async function ensurePdfLib() {
    if (!window.PDFLib) {
      await loadScriptOnce('/static/vendor/pdf-lib.min.js');
    }
    if (!window.PDFLib) {
      throw new Error('PDF 裁切引擎初始化失败');
    }
    return window.PDFLib;
  }

  async function ensureHtml2Canvas() {
    if (!window.html2canvas) {
      await loadScriptOnce('/static/vendor/html2canvas.min.js');
    }
    if (!window.html2canvas) {
      throw new Error('页面渲染引擎初始化失败');
    }
    return window.html2canvas;
  }

  async function ensureDocxPreview() {
    if (!window.JSZip) {
      await loadScriptOnce('/static/vendor/jszip.min.js');
    }
    if (!window.docx) {
      await loadScriptOnce('/static/vendor/docx-preview.min.js');
    }
    if (!window.docx || typeof window.docx.renderAsync !== 'function') {
      throw new Error('Word 离线预览引擎初始化失败');
    }
    return window.docx;
  }

  async function ensureSheetJs() {
    if (!window.XLSX) {
      await loadScriptOnce('/static/vendor/xlsx.mini.min.js');
    }
    if (!window.XLSX || typeof window.XLSX.read !== 'function') {
      throw new Error('Excel 离线预览引擎初始化失败');
    }
    return window.XLSX;
  }

  function buildLocalOfficeSlices(containerEl, isLandscapeDefault = false) {
    const slices = [];
    const sections = Array.from(containerEl.querySelectorAll('section.fp-docx, section.fp-xlsx-sheet'));
    const targets = sections.length > 0 ? sections : [containerEl];

    targets.forEach((sec) => {
      const rect = sec.getBoundingClientRect();
      const totalW = Math.max(300, Math.round(rect.width || sec.scrollWidth || (isLandscapeDefault ? 1123 : 794)));
      const totalH = Math.max(300, Math.round(rect.height || sec.scrollHeight || (isLandscapeDefault ? 794 : 1123)));
      const isLand = sec.dataset.landscape === '1' || totalW > totalH * 1.05;
      const stdPageH = Math.round(isLand ? (totalW * 210) / 297 : (totalW * 297) / 210);

      if (totalH <= stdPageH * 1.15) {
        slices.push({
          el: sec,
          yOffset: 0,
          sliceH: totalH,
          totalW,
          isLandscape: isLand,
        });
      } else {
        let y = 0;
        while (y < totalH - 20) {
          const h = Math.min(stdPageH, totalH - y);
          slices.push({
            el: sec,
            yOffset: y,
            sliceH: h,
            totalW,
            isLandscape: isLand,
          });
          y += stdPageH;
        }
      }
    });
    return slices;
  }

  async function prepareLocalOfficeDocument(file, sessionSeq) {
    const isDocx = isLocalDocxFile(file);
    const stage = document.createElement('div');
    stage.className = 'local-office-stage';
    document.body.appendChild(stage);
    state.localOfficeStage = stage;

    const rawBytes = await file.arrayBuffer();
    if (sessionSeq !== state.fileSessionSeq) return [];

    if (isDocx) {
      const [docxLib] = await Promise.all([ensureDocxPreview(), ensureHtml2Canvas()]);
      if (sessionSeq !== state.fileSessionSeq) return [];
      stage.style.width = '900px';
      await docxLib.renderAsync(rawBytes, stage, null, {
        className: 'fp-docx',
        inWrapper: true,
        ignoreWidth: false,
        ignoreHeight: false,
        breakPages: true,
        ignoreLastRenderedPageBreak: true,
        experimental: true,
      });
      // 等待内嵌图片加载完毕
      const imgs = Array.from(stage.querySelectorAll('img'));
      await Promise.all(
        imgs.map((im) => (im.complete ? Promise.resolve() : new Promise((r) => { im.onload = r; im.onerror = r; })))
      );
      if (sessionSeq !== state.fileSessionSeq) return [];
      return buildLocalOfficeSlices(stage, false);
    }

    // Excel (.xlsx / .xls)
    const [XLSX] = await Promise.all([ensureSheetJs(), ensureHtml2Canvas()]);
    if (sessionSeq !== state.fileSessionSeq) return [];
    const wb = XLSX.read(rawBytes, { type: 'array' });
    const sheetNames = wb.SheetNames || [];
    const multiSheet = sheetNames.length > 1;

    sheetNames.forEach((sName) => {
      const ws = wb.Sheets[sName];
      if (!ws || !ws['!ref']) return;
      const range = XLSX.utils.decode_range(ws['!ref']);
      const colCount = Math.max(1, range.e.c - range.s.c + 1);
      const isLand = colCount >= 7;
      const sheetW = isLand ? 1123 : 794;

      const sec = document.createElement('section');
      sec.className = 'fp-xlsx-sheet';
      sec.dataset.landscape = isLand ? '1' : '0';
      sec.style.width = `${sheetW}px`;

      if (multiSheet) {
        const h = document.createElement('div');
        h.className = 'fp-xlsx-title';
        h.textContent = sName;
        sec.appendChild(h);
      }

      const wrap = document.createElement('div');
      wrap.className = 'fp-xlsx-table-wrap';
      wrap.innerHTML = XLSX.utils.sheet_to_html(ws, { editable: false });
      sec.appendChild(wrap);
      stage.appendChild(sec);

      // 若列数极多超出页面宽度，等比收窄表格使其完整显示在纸面内不截断
      const tbl = wrap.querySelector('table');
      if (tbl) {
        const innerW = sheetW - 52;
        const actualW = tbl.scrollWidth || innerW;
        if (actualW > innerW + 4) {
          const ratio = Math.max(0.42, innerW / actualW);
          tbl.style.fontSize = `${Math.max(8, Math.round(12 * ratio * 10) / 10)}px`;
          tbl.style.tableLayout = 'fixed';
          tbl.style.width = `${innerW}px`;
        }
      }
    });

    if (sessionSeq !== state.fileSessionSeq) return [];
    if (!stage.children.length) {
      throw new Error('该 Excel 文件内容为空');
    }
    return buildLocalOfficeSlices(stage, false);
  }

  async function renderLocalOfficeSliceToBlob(slice, scale = 1.25, quality = 0.86) {
    const h2c = await ensureHtml2Canvas();
    const canvas = await h2c(slice.el, {
      scale,
      x: 0,
      y: slice.yOffset,
      width: slice.totalW,
      height: slice.sliceH,
      windowWidth: slice.totalW,
      windowHeight: Math.max(slice.sliceH, slice.el.scrollHeight || slice.sliceH),
      backgroundColor: '#ffffff',
      useCORS: true,
      logging: false,
    });
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
    if (!blob) throw new Error('渲染文档页面失败');
    return { blob, widthPx: canvas.width, heightPx: canvas.height, isLandscape: slice.isLandscape };
  }

  async function renderLocalOfficePageToUrl(pageIndex) {
    if (state.localOfficePageCache.has(pageIndex)) {
      return state.localOfficePageCache.get(pageIndex);
    }
    const slice = state.localOfficePages[pageIndex];
    if (!slice) throw new Error('页面索引超出范围');
    const { blob } = await renderLocalOfficeSliceToBlob(slice, 1.2, 0.84);
    const url = URL.createObjectURL(blob);
    if (state.localOfficePageCache.size >= 16) {
      const oldestKey = state.localOfficePageCache.keys().next().value;
      const oldestUrl = state.localOfficePageCache.get(oldestKey);
      if (oldestUrl && oldestUrl.startsWith('blob:')) URL.revokeObjectURL(oldestUrl);
      state.localOfficePageCache.delete(oldestKey);
    }
    state.localOfficePageCache.set(pageIndex, url);
    return url;
  }

  async function buildLocalOfficePrintFile(file, indices, dpiVal) {
    const printScale = parseInt(dpiVal || '300', 10) >= 600 ? 2.8 : 2.2;
    if (indices.length === 1) {
      const slice = state.localOfficePages[indices[0]];
      const { blob } = await renderLocalOfficeSliceToBlob(slice, printScale, 0.90);
      const outName = file.name.replace(/\.(docx|xlsx|xls)$/i, '') + `_p${indices[0] + 1}.jpg`;
      return new File([blob], outName, { type: 'image/jpeg', lastModified: file.lastModified });
    }
    const PDFLib = await ensurePdfLib();
    const outDoc = await PDFLib.PDFDocument.create();
    for (const idx of indices) {
      const slice = state.localOfficePages[idx];
      const { blob, isLandscape } = await renderLocalOfficeSliceToBlob(slice, printScale, 0.88);
      const jpgBytes = await blob.arrayBuffer();
      const jpgImg = await outDoc.embedJpg(jpgBytes);
      const pageW = isLandscape ? 842 : 595;
      const pageH = isLandscape ? 595 : 842;
      const p = outDoc.addPage([pageW, pageH]);
      const scale = Math.min(pageW / jpgImg.width, pageH / jpgImg.height);
      const drawW = jpgImg.width * scale;
      const drawH = jpgImg.height * scale;
      p.drawImage(jpgImg, {
        x: (pageW - drawW) / 2,
        y: (pageH - drawH) / 2,
        width: drawW,
        height: drawH,
      });
    }
    const outBytes = await outDoc.save();
    const pdfName = file.name.replace(/\.(docx|xlsx|xls)$/i, '') + '.pdf';
    return new File([outBytes], pdfName, { type: 'application/pdf', lastModified: file.lastModified });
  }

  function parsePageRangeLocal(pageRange, totalPages) {
    const spec = String(pageRange || '').trim();
    if (!spec || spec.toLowerCase() === 'all' || spec === '全部') {
      return Array.from({ length: totalPages }, (_, i) => i);
    }
    const indices = [];
    const seen = new Set();
    const parts = spec.replace(/，/g, ',').replace(/\s+/g, '').split(',');
    for (const part of parts) {
      if (!part) continue;
      if (part.includes('-')) {
        const [aRaw, bRaw] = part.split('-', 2);
        let start = aRaw ? parseInt(aRaw, 10) : 1;
        let end = bRaw ? parseInt(bRaw, 10) : totalPages;
        if (!Number.isFinite(start) || !Number.isFinite(end)) {
          throw new Error(`无效的页码范围: ${part}`);
        }
        if (start > end) [start, end] = [end, start];
        for (let p = Math.max(1, start); p <= Math.min(totalPages, end); p += 1) {
          if (!seen.has(p - 1)) {
            seen.add(p - 1);
            indices.push(p - 1);
          }
        }
      } else {
        const p = parseInt(part, 10);
        if (!Number.isFinite(p)) {
          throw new Error(`无效的页码: ${part}`);
        }
        if (p >= 1 && p <= totalPages && !seen.has(p - 1)) {
          seen.add(p - 1);
          indices.push(p - 1);
        }
      }
    }
    if (indices.length === 0) {
      throw new Error(`页码范围 "${pageRange}" 超出总页数 ${totalPages}`);
    }
    return indices;
  }

  async function renderLocalPdfPageToUrl(pdfDoc, pageIndex) {
    if (state.localPdfPageCache.has(pageIndex)) {
      return state.localPdfPageCache.get(pageIndex);
    }
    const page = await pdfDoc.getPage(pageIndex + 1);
    const baseVp = page.getViewport({ scale: 1.0 });
    const targetMaxPx = 920;
    const scale = Math.min(2.0, Math.max(0.6, targetMaxPx / Math.max(baseVp.width, baseVp.height)));
    const viewport = page.getViewport({ scale });

    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(viewport.width));
    canvas.height = Math.max(1, Math.round(viewport.height));
    const ctx = canvas.getContext('2d', { alpha: false });
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    await page.render({ canvasContext: ctx, viewport }).promise;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.84));
    const url = blob ? URL.createObjectURL(blob) : canvas.toDataURL('image/jpeg', 0.84);

    // 限制缓存上限避免移动端内存过高
    if (state.localPdfPageCache.size >= 16) {
      const oldestKey = state.localPdfPageCache.keys().next().value;
      const oldestUrl = state.localPdfPageCache.get(oldestKey);
      if (oldestUrl && oldestUrl.startsWith('blob:')) URL.revokeObjectURL(oldestUrl);
      state.localPdfPageCache.delete(oldestKey);
    }
    state.localPdfPageCache.set(pageIndex, url);
    return url;
  }

  async function renderPdfPageToPrintBlob(pdfDoc, pageIndex, dpiVal) {
    const page = await pdfDoc.getPage(pageIndex + 1);
    const baseVp = page.getViewport({ scale: 1.0 });
    const targetDpi = parseInt(dpiVal || '300', 10) >= 600 ? 300 : 220;
    const scale = Math.min(4.2, Math.max(1.5, targetDpi / 72));
    const viewport = page.getViewport({ scale });

    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(viewport.width));
    canvas.height = Math.max(1, Math.round(viewport.height));
    const ctx = canvas.getContext('2d', { alpha: false });
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    await page.render({ canvasContext: ctx, viewport }).promise;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.90));
    if (!blob) throw new Error('本地渲染打印页失败');
    return { blob, widthPt: baseVp.width, heightPt: baseVp.height };
  }

  async function extractOrRenderPdfSubsetLocal(file, pdfDoc, indices, dpiVal) {
    // 超大 PDF (>3MB) 仅打 1~5 页时，跳过纯 JS 解析整份 40MB 的 pdf-lib，直接用本地高速 CPU 的 pdf.js 渲染目标页
    if (pdfDoc && file.size > FAST_RENDER_PDF_BYTES && indices.length >= 1 && indices.length <= FAST_RENDER_MAX_PAGES) {
      if (indices.length === 1) {
        const { blob } = await renderPdfPageToPrintBlob(pdfDoc, indices[0], dpiVal);
        const outName = file.name.replace(/\.pdf$/i, '') + `_p${indices[0] + 1}.jpg`;
        return new File([blob], outName, { type: 'image/jpeg', lastModified: file.lastModified });
      }
      const PDFLib = await ensurePdfLib();
      const outDoc = await PDFLib.PDFDocument.create();
      for (const idx of indices) {
        const { blob, widthPt, heightPt } = await renderPdfPageToPrintBlob(pdfDoc, idx, dpiVal);
        const jpgBytes = await blob.arrayBuffer();
        const jpgImg = await outDoc.embedJpg(jpgBytes);
        const p = outDoc.addPage([widthPt, heightPt]);
        p.drawImage(jpgImg, { x: 0, y: 0, width: widthPt, height: heightPt });
      }
      const outBytes = await outDoc.save();
      return new File([outBytes], file.name, { type: 'application/pdf', lastModified: file.lastModified });
    }
    return extractPdfPagesLocal(file, indices);
  }

  async function extractPdfPagesLocal(file, indices) {
    const PDFLib = await ensurePdfLib();
    const rawBytes = await file.arrayBuffer();
    const srcDoc = await PDFLib.PDFDocument.load(rawBytes, { ignoreEncryption: true });
    const outDoc = await PDFLib.PDFDocument.create();
    const copied = await outDoc.copyPages(srcDoc, indices);
    copied.forEach((p) => outDoc.addPage(p));
    const outBytes = await outDoc.save();
    return new File([outBytes], file.name, { type: 'application/pdf', lastModified: file.lastModified });
  }

  async function optimizeImageForUpload(file) {
    // 仅对大于 1.5MB 的常见照片做智能保真压缩（保持 A4 300~600 DPI 足够清晰度，大幅减少公网上传时间）
    const name = (file.name || '').toLowerCase();
    if (!/\.(jpe?g|png|webp)$/.test(name) || file.size < 1.5 * 1024 * 1024) {
      return file;
    }
    const dpiVal = parseInt(getSelectedEffectiveDpi(), 10) || 300;
    const maxEdge = dpiVal >= 600 ? 4800 : 3200;

    let bitmap = null;
    try {
      if (typeof createImageBitmap === 'function') {
        bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
      }
    } catch (_) {
      bitmap = null;
    }

    try {
      let srcW;
      let srcH;
      let drawSrc = bitmap;

      if (!drawSrc) {
        drawSrc = await new Promise((resolve, reject) => {
          const img = new Image();
          const tmpUrl = URL.createObjectURL(file);
          img.onload = () => {
            URL.revokeObjectURL(tmpUrl);
            resolve(img);
          };
          img.onerror = (err) => {
            URL.revokeObjectURL(tmpUrl);
            reject(err);
          };
          img.src = tmpUrl;
        });
        srcW = drawSrc.naturalWidth || drawSrc.width;
        srcH = drawSrc.naturalHeight || drawSrc.height;
      } else {
        srcW = bitmap.width;
        srcH = bitmap.height;
      }

      if (!srcW || !srcH) return file;
      const scale = Math.min(1, maxEdge / Math.max(srcW, srcH));
      const dstW = Math.max(1, Math.round(srcW * scale));
      const dstH = Math.max(1, Math.round(srcH * scale));

      const canvas = document.createElement('canvas');
      canvas.width = dstW;
      canvas.height = dstH;
      const ctx = canvas.getContext('2d', { alpha: false });
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, dstW, dstH);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(drawSrc, 0, 0, dstW, dstH);

      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.88));
      if (!blob || blob.size >= file.size * 0.82) {
        return file;
      }
      const outName = file.name.replace(/\.(png|webp|jpeg|jpg)$/i, '') + '.jpg';
      return new File([blob], outName, { type: 'image/jpeg', lastModified: file.lastModified });
    } catch (_) {
      return file;
    } finally {
      if (bitmap && typeof bitmap.close === 'function') {
        try { bitmap.close(); } catch (_) {}
      }
    }
  }

  function postFormWithProgress(url, formData, onProgress, onXhrCreated = null) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      if (typeof onXhrCreated === 'function') {
        onXhrCreated(xhr);
      } else {
        if (state.uploadXhr) {
          try { state.uploadXhr.abort(); } catch (_) {}
        }
        state.uploadXhr = xhr;
      }
      xhr.open('POST', url, true);
      xhr.responseType = 'json';

      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && ev.total > 0 && typeof onProgress === 'function') {
          onProgress(Math.min(99, Math.round((ev.loaded / ev.total) * 100)));
        }
      };

      xhr.onload = () => {
        if (state.uploadXhr === xhr) state.uploadXhr = null;
        let data = xhr.response;
        if (!data && xhr.responseText) {
          try { data = JSON.parse(xhr.responseText); } catch (_) { data = {}; }
        }
        data = data || {};
        if (xhr.status === 401) {
          $('#login-overlay').classList.remove('hidden');
          reject(new Error('需要输入访问密码'));
          return;
        }
        if (xhr.status < 200 || xhr.status >= 300) {
          reject(new Error(data.detail || `上传失败 (${xhr.status})`));
          return;
        }
        resolve(data);
      };

      xhr.onerror = () => {
        if (state.uploadXhr === xhr) state.uploadXhr = null;
        reject(new Error('网络异常，上传中断，请重试'));
      };
      xhr.onabort = () => {
        if (state.uploadXhr === xhr) state.uploadXhr = null;
        reject(new Error('上传已取消'));
      };

      xhr.send(formData);
    });
  }

  function getServerPreviewUrl(savedName, page) {
    return `/api/preview/${encodeURIComponent(savedName)}?page=${page}`;
  }

  function prefetchNeighborPages(info, currentPage) {
    if (!info || !info.total_pages || info.total_pages <= 1) return;
    if (info.mode === 'local-pdf' && state.localPdfDoc) {
      const nextP = currentPage + 1;
      if (nextP < info.total_pages && !state.localPdfPageCache.has(nextP)) {
        const docRef = state.localPdfDoc;
        setTimeout(() => {
          if (state.localPdfDoc === docRef) {
            renderLocalPdfPageToUrl(docRef, nextP).catch(() => {});
          }
        }, 50);
      }
      return;
    }
    if (info.mode === 'local-office' && state.localOfficePages.length > 1) {
      const nextP = currentPage + 1;
      if (nextP < info.total_pages && !state.localOfficePageCache.has(nextP)) {
        const mySeq = state.fileSessionSeq;
        setTimeout(() => {
          if (mySeq === state.fileSessionSeq) {
            renderLocalOfficePageToUrl(nextP).catch(() => {});
          }
        }, 80);
      }
      return;
    }
    if (!info.saved_name) return;
    if (info.type === 'image' && info.total_pages <= 1) return;
    const candidates = [currentPage + 1, currentPage + 2, currentPage - 1].filter(
      (p) => p >= 0 && p < info.total_pages
    );
    candidates.forEach((p) => {
      const url = getServerPreviewUrl(info.saved_name, p);
      if (state.prefetchedPreviews.has(url)) return;
      state.prefetchedPreviews.add(url);
      const pre = new Image();
      pre.decoding = 'async';
      pre.src = url;
    });
  }

  function startBackgroundFullPreUpload(file, isImage, sessionSeq) {
    abortPreUpload();
    const mySeq = ++state.preUploadSeq;
    const curDpi = getSelectedEffectiveDpi();
    const task = {
      id: mySeq,
      kind: 'full',
      subsetKey: 'ALL',
      rawRange: '',
      dpi: curDpi,
      status: 'preparing',
      progress: 0,
      onProgress: null,
      savedName: null,
      xhr: null,
      promise: null,
    };
    state.preUpload = task;
    state.isUploading = true;

    const isStale = () => sessionSeq !== state.fileSessionSeq || mySeq !== state.preUploadSeq || task.status === 'aborted';

    task.promise = (async () => {
      try {
        const uploadFile = isImage ? await optimizeImageForUpload(file) : file;
        if (isStale()) throw new Error('上传已取消');

        task.status = 'uploading';
        const fd = new FormData();
        fd.append('file', uploadFile, uploadFile.name);
        const res = await postFormWithProgress(
          '/api/upload?inline_preview=false',
          fd,
          (pct) => {
            if (isStale()) return;
            task.progress = pct;
            if (typeof task.onProgress === 'function') {
              task.onProgress(pct);
            }
          },
          (xhr) => {
            task.xhr = xhr;
          }
        );

        if (isStale()) throw new Error('上传已取消');
        task.status = 'done';
        task.progress = 100;
        task.savedName = res.saved_name;
        task.xhr = null;
        state.isUploading = false;
        state.fullSavedName = res.saved_name;
        state.fullSavedDpi = curDpi;

        if (state.uploadedFile) {
          state.uploadedFile.saved_name = res.saved_name;
          if (!state.uploadedFile.total_pages && res.total_pages) {
            state.uploadedFile.total_pages = res.total_pages;
          }
          updatePreviewFileInfo();
          // 若本地 PDF 预览之前降级，收到服务端 saved_name 后自动补显预览
          if (state.uploadedFile.mode === 'server-fallback') {
            renderPreviewPage();
          }
        }
        return res.saved_name;
      } catch (err) {
        if (state.preUpload === task) {
          task.xhr = null;
          state.isUploading = false;
          if (!isStale()) {
            task.status = 'error';
          }
        }
        throw err;
      }
    })();

    // 静默捕获未显式 await 的后台预传异常（点击打印时会妥善处理或重试）
    task.promise.catch(() => {});
    return task;
  }

  function startBackgroundSubsetPdfPreUpload(file, indices, rawRange, sessionSeq) {
    // 先取消之前正在进行的整份上传或旧页码上传，再仅发送需要的页面
    abortPreUpload();
    const mySeq = ++state.preUploadSeq;
    const subsetKey = indices.join(',');
    const task = {
      id: mySeq,
      kind: 'subset',
      subsetKey,
      rawRange,
      dpi: '',
      status: 'preparing',
      progress: 0,
      onProgress: null,
      savedName: null,
      xhr: null,
      promise: null,
    };
    state.preUpload = task;
    state.isUploading = true;

    const isStale = () => sessionSeq !== state.fileSessionSeq || mySeq !== state.preUploadSeq || task.status === 'aborted';

    task.promise = (async () => {
      try {
        const curDpi = getSelectedEffectiveDpi();
        const miniFile = await extractOrRenderPdfSubsetLocal(file, state.localPdfDoc, indices, curDpi);
        if (isStale()) throw new Error('上传已取消');

        task.status = 'uploading';
        const fd = new FormData();
        fd.append('file', miniFile, miniFile.name);
        const res = await postFormWithProgress(
          '/api/upload?inline_preview=false',
          fd,
          (pct) => {
            if (isStale()) return;
            task.progress = pct;
            if (typeof task.onProgress === 'function') {
              task.onProgress(pct);
            }
          },
          (xhr) => {
            task.xhr = xhr;
          }
        );

        if (isStale()) throw new Error('上传已取消');
        task.status = 'done';
        task.progress = 100;
        task.savedName = res.saved_name;
        task.xhr = null;
        state.isUploading = false;
        return res.saved_name;
      } catch (err) {
        if (state.preUpload === task) {
          task.xhr = null;
          state.isUploading = false;
          if (!isStale()) {
            task.status = 'error';
          }
        }
        throw err;
      }
    })();

    task.promise.catch(() => {});
    return task;
  }

  function handlePageRangeChanged() {
    const info = state.uploadedFile;
    if (!info || info.type !== 'pdf' || !state.localFile || !info.total_pages || info.total_pages <= 1) {
      return;
    }
    const rawRange = $('#file-pages').value.trim();
    const sessionSeq = state.fileSessionSeq;

    // 整份 PDF 若早已 100% 传完，无需取消也不必重传（打印时直接用服务端整份 + page_range 秒打）
    if (state.fullSavedName) {
      return;
    }

    if (!rawRange || rawRange.toLowerCase() === 'all' || rawRange === '全部') {
      // 用户清空页码范围回到“全部”：仅对 ≤ 8MB 的常规 PDF 自动后台预传整份（避免超大 PDF 堵网）
      if (
        state.localFile.size <= BIG_PDF_SKIP_PREUPLOAD_BYTES &&
        (!state.preUpload || state.preUpload.kind !== 'full' || state.preUpload.status === 'error')
      ) {
        startBackgroundFullPreUpload(state.localFile, false, sessionSeq);
      }
      return;
    }

    let indices;
    try {
      indices = parsePageRangeLocal(rawRange, info.total_pages);
    } catch (_) {
      return;
    }

    if (indices.length < info.total_pages) {
      const subsetKey = indices.join(',');
      if (
        state.preUpload &&
        state.preUpload.kind === 'subset' &&
        state.preUpload.subsetKey === subsetKey &&
        state.preUpload.status !== 'error' &&
        state.preUpload.status !== 'aborted'
      ) {
        return;
      }
      // 立即取消之前的整份上传或旧页码上传，仅裁切并上传需要的页面
      startBackgroundSubsetPdfPreUpload(state.localFile, indices, rawRange, sessionSeq);
    }
  }

  $('#file-pages').addEventListener('input', () => {
    if (state.pageRangeTimer) clearTimeout(state.pageRangeTimer);
    state.pageRangeTimer = setTimeout(handlePageRangeChanged, 350);
  });
  $('#file-pages').addEventListener('change', () => {
    if (state.pageRangeTimer) clearTimeout(state.pageRangeTimer);
    handlePageRangeChanged();
  });

  if ($('#file-resolution')) {
    $('#file-resolution').addEventListener('change', () => {
      state.fileResolution = $('#file-resolution').value;
      const info = state.uploadedFile;
      if (!info || info.type !== 'image' || !state.localFile || state.localFile.size < 1.5 * 1024 * 1024) {
        return;
      }
      const curDpi = getSelectedEffectiveDpi();
      if (state.fullSavedDpi === curDpi && state.fullSavedName) return;
      state.fullSavedName = null;
      startBackgroundFullPreUpload(state.localFile, true, state.fileSessionSeq);
    });
  }

  async function handleFileSelected(file) {
    const overlay = $('#upload-status-overlay');
    const statusText = $('#upload-status-text');
    cleanupAllLocalPreviewState();
    const sessionSeq = state.fileSessionSeq;
    state.uploadedFile = null;
    state.previewPage = 0;
    $('#file-pages').value = '';

    const isInstantImage = isBrowserPreviewableImage(file);
    const isPdf = isPdfFile(file);

    // 1. 所有常见图片：0ms 本地直出预览 + 后台同步预上传（不阻塞操作）
    if (isInstantImage) {
      const localUrl = URL.createObjectURL(file);
      state.localPreviewUrl = localUrl;
      state.localFile = file;
      state.uploadedFile = {
        mode: 'local-image',
        filename: file.name,
        size: file.size,
        type: 'image',
        total_pages: 1,
        previewable: true,
      };
      dropZone.classList.add('hidden');
      $('#file-preview-box').classList.remove('hidden');
      $('#btn-clear-file').classList.remove('hidden');
      $('#preview-filename').textContent = file.name;
      updatePreviewFileInfo();
      $('#btn-submit-file').disabled = false;
      setUniformMargins(10);
      renderPreviewPage();
      startBackgroundFullPreUpload(file, true, sessionSeq);
      fileInput.value = '';
      return;
    }

    // 2. 所有 PDF：本地极速预览与后台预上传同步启动（预览区直接本地出图，不显示上传浮层）
    if (isPdf) {
      state.localFile = file;
      state.uploadedFile = {
        mode: 'local-pdf',
        filename: file.name,
        size: file.size,
        type: 'pdf',
        total_pages: 0,
        previewable: true,
      };
      dropZone.classList.add('hidden');
      $('#file-preview-box').classList.remove('hidden');
      $('#btn-clear-file').classList.remove('hidden');
      $('#preview-filename').textContent = file.name;
      updatePreviewFileInfo();
      $('#preview-img').classList.add('hidden');
      $('#preview-pager').classList.add('hidden');
      $('#preview-placeholder').textContent = '正在加载预览...';
      $('#preview-placeholder').classList.remove('hidden');
      $('#btn-submit-file').disabled = false;
      setUniformMargins(0);

      // 线 A：优先确保 pdf.js 就绪并立即在浏览器本地渲染预览；常规 PDF (≤ 8MB) 同步后台静默预上传，超大 PDF 待选页码或点打印时再传
      (async () => {
        try {
          const pdfjsLib = await ensurePdfJs();
          if (sessionSeq !== state.fileSessionSeq) return;
          if (file.size <= BIG_PDF_SKIP_PREUPLOAD_BYTES) {
            startBackgroundFullPreUpload(file, false, sessionSeq);
          }
          const rawBytes = await file.arrayBuffer();
          if (sessionSeq !== state.fileSessionSeq) return;
          const pdfDoc = await pdfjsLib.getDocument({ data: rawBytes }).promise;
          if (sessionSeq !== state.fileSessionSeq) {
            try { pdfDoc.destroy(); } catch (_) {}
            return;
          }
          state.localPdfDoc = pdfDoc;
          state.uploadedFile.total_pages = pdfDoc.numPages || 1;
          updatePreviewFileInfo();
          await renderPreviewPage();
          // 若用户在本地解析期间已输入页码范围，立即触发智能抢占裁切
          if ($('#file-pages').value.trim()) {
            handlePageRangeChanged();
          }
        } catch (_) {
          if (sessionSeq !== state.fileSessionSeq) return;
          cleanupLocalPdf();
          if (!state.preUpload && !state.fullSavedName) {
            startBackgroundFullPreUpload(file, false, sessionSeq);
          }
          if (state.uploadedFile) {
            state.uploadedFile.mode = 'server-fallback';
            if (state.fullSavedName) {
              renderPreviewPage();
            } else {
              $('#preview-placeholder').textContent = '正在加载预览...';
            }
          }
        }
      })();

      fileInput.value = '';
      return;
    }

    // 2.5 无 Office 主机下的 Word (.docx) / Excel (.xlsx/.xls)：浏览器本地离线渲染预览，打印时直出高清页
    const canLocalOffice = isLocalDocxFile(file) || isLocalExcelFile(file);
    if (canLocalOffice && !state.hasOfficeConverter) {
      state.localFile = file;
      state.uploadedFile = {
        mode: 'local-office',
        filename: file.name,
        size: file.size,
        type: 'office',
        total_pages: 0,
        previewable: true,
      };
      dropZone.classList.add('hidden');
      $('#file-preview-box').classList.remove('hidden');
      $('#btn-clear-file').classList.remove('hidden');
      $('#preview-filename').textContent = file.name;
      updatePreviewFileInfo();
      $('#preview-img').classList.add('hidden');
      $('#preview-pager').classList.add('hidden');
      $('#preview-placeholder').textContent = '正在加载预览...';
      $('#preview-placeholder').classList.remove('hidden');
      $('#btn-submit-file').disabled = true;
      setUniformMargins(0);

      (async () => {
        try {
          const slices = await prepareLocalOfficeDocument(file, sessionSeq);
          if (sessionSeq !== state.fileSessionSeq) return;
          if (!slices || slices.length === 0) {
            throw new Error('文档无可预览页面');
          }
          state.localOfficePages = slices;
          state.uploadedFile.total_pages = slices.length;
          updatePreviewFileInfo();
          $('#btn-submit-file').disabled = false;
          await renderPreviewPage();
        } catch (err) {
          if (sessionSeq !== state.fileSessionSeq) return;
          cleanupLocalOffice();
          state.uploadedFile.previewable = false;
          $('#preview-placeholder').textContent = (err && err.message) || '该文档本地解析失败，建议导出为 PDF 后打印';
          $('#preview-placeholder').classList.remove('hidden');
          $('#preview-img').classList.add('hidden');
          $('#btn-submit-file').disabled = true;
        }
      })();

      fileInput.value = '';
      return;
    }

    // 2.6 无 Office 主机下的老旧二进制 .doc / .ppt / .pptx：即时友好提示，避免无意义上传
    if (isUnsupportedLegacyOffice(file) && !state.hasOfficeConverter) {
      state.uploadedFile = {
        mode: 'unsupported-office',
        filename: file.name,
        size: file.size,
        type: 'office',
        total_pages: 0,
        previewable: false,
      };
      dropZone.classList.add('hidden');
      $('#file-preview-box').classList.remove('hidden');
      $('#btn-clear-file').classList.remove('hidden');
      $('#preview-filename').textContent = file.name;
      updatePreviewFileInfo();
      $('#preview-img').classList.add('hidden');
      $('#preview-pager').classList.add('hidden');
      $('#preview-placeholder').textContent = '当前打印主机未安装 Office，暂不支持 .doc / .ppt 格式，建议另存为 .docx 或导出 PDF 后打印';
      $('#preview-placeholder').classList.remove('hidden');
      $('#btn-submit-file').disabled = true;
      fileInput.value = '';
      return;
    }

    // 3. Office (主机已装 Office) / TXT / TIFF：服务端解析预览
    state.isUploading = true;
    statusText.textContent = '正在加载预览...';
    overlay.classList.remove('hidden');

    try {
      const fd = new FormData();
      fd.append('file', file, file.name);
      const info = await postFormWithProgress('/api/upload', fd, (pct) => {
        statusText.textContent = pct < 100
          ? `正在加载预览 (${pct}%)...`
          : '正在加载预览...';
      });
      if (sessionSeq !== state.fileSessionSeq) return;

      // 若主机虽然探测到部分 Office 但当前文件转换失败（如只装 Word 未装 Excel），自动无缝回退浏览器本地离线渲染
      if (info.previewable === false && (isLocalDocxFile(file) || isLocalExcelFile(file))) {
        overlay.classList.add('hidden');
        state.localFile = file;
        state.uploadedFile = {
          mode: 'local-office',
          filename: file.name,
          size: file.size,
          type: 'office',
          total_pages: 0,
          previewable: true,
        };
        dropZone.classList.add('hidden');
        $('#file-preview-box').classList.remove('hidden');
        $('#btn-clear-file').classList.remove('hidden');
        $('#preview-filename').textContent = file.name;
        updatePreviewFileInfo();
        $('#preview-img').classList.add('hidden');
        $('#preview-pager').classList.add('hidden');
        $('#preview-placeholder').textContent = '正在加载预览...';
        $('#preview-placeholder').classList.remove('hidden');
        setUniformMargins(0);
        try {
          const slices = await prepareLocalOfficeDocument(file, sessionSeq);
          if (sessionSeq !== state.fileSessionSeq) return;
          if (slices && slices.length > 0) {
            state.localOfficePages = slices;
            state.uploadedFile.total_pages = slices.length;
            updatePreviewFileInfo();
            $('#btn-submit-file').disabled = false;
            await renderPreviewPage();
            return;
          }
        } catch (_) {
          cleanupLocalOffice();
        }
      }

      state.uploadedFile = info;
      state.uploadedFile.filename = file.name;
      state.fullSavedName = info.saved_name;
      state.previewPage = 0;

      dropZone.classList.add('hidden');
      $('#file-preview-box').classList.remove('hidden');
      $('#btn-clear-file').classList.remove('hidden');
      $('#preview-filename').textContent = file.name;
      updatePreviewFileInfo();
      $('#btn-submit-file').disabled = false;

      setUniformMargins(info.type === 'image' ? 10 : 0);
      renderPreviewPage();
    } catch (err) {
      if (err && err.message !== '上传已取消') {
        toast(err.message, 'error', $('.file-stage-wrap'));
      }
    } finally {
      state.isUploading = false;
      overlay.classList.add('hidden');
      fileInput.value = '';
    }
  }

  async function renderPreviewPage() {
    const info = state.uploadedFile;
    if (!info) return;
    const imgEl = $('#preview-img');
    const holder = $('#preview-placeholder');
    const pager = $('#preview-pager');

    if (info.previewable === false || info.type === 'unknown') {
      imgEl.classList.add('hidden');
      pager.classList.add('hidden');
      holder.classList.remove('hidden');
      holder.textContent = info.type === 'office'
        ? '本机未检测到 Microsoft Office / WPS / LibreOffice，无法预览此 Office 文档，建议先导出为 PDF 后再打印'
        : '该文件格式暂不支持直接预览';
      return;
    }

    if (info.total_pages > 1) {
      pager.classList.remove('hidden');
      $('#preview-page-label').textContent = `第 ${state.previewPage + 1} / ${info.total_pages} 页`;
      $('#btn-prev-page').disabled = state.previewPage <= 0;
      $('#btn-next-page').disabled = state.previewPage >= info.total_pages - 1;
    } else {
      pager.classList.add('hidden');
    }

    if (info.mode === 'local-pdf' && state.localPdfDoc) {
      const seq = ++state.localPdfRenderSeq;
      const targetPage = state.previewPage;
      const docRef = state.localPdfDoc;
      try {
        const url = await renderLocalPdfPageToUrl(docRef, targetPage);
        if (seq !== state.localPdfRenderSeq || state.localPdfDoc !== docRef) return;
        holder.classList.add('hidden');
        imgEl.classList.remove('hidden');
        imgEl.src = url;
        prefetchNeighborPages(info, targetPage);
      } catch (_) {
        if (seq !== state.localPdfRenderSeq) return;
        holder.textContent = '当前页本地渲染失败，仍可直接提交打印';
        holder.classList.remove('hidden');
        imgEl.classList.add('hidden');
      }
      return;
    }

    if (info.mode === 'local-office' && state.localOfficePages.length > 0) {
      const seq = ++state.localOfficeRenderSeq;
      const targetPage = state.previewPage;
      try {
        const url = await renderLocalOfficePageToUrl(targetPage);
        if (seq !== state.localOfficeRenderSeq) return;
        holder.classList.add('hidden');
        imgEl.classList.remove('hidden');
        imgEl.src = url;
        prefetchNeighborPages(info, targetPage);
      } catch (_) {
        if (seq !== state.localOfficeRenderSeq) return;
        holder.textContent = '当前页预览加载失败';
        holder.classList.remove('hidden');
        imgEl.classList.add('hidden');
      }
      return;
    }

    holder.classList.add('hidden');
    imgEl.classList.remove('hidden');

    if (info.type === 'image' && info.total_pages <= 1 && state.localPreviewUrl) {
      if (imgEl.src !== state.localPreviewUrl) {
        imgEl.src = state.localPreviewUrl;
      }
    } else if (state.previewPage === 0 && info.first_preview) {
      imgEl.src = info.first_preview;
    } else if (info.saved_name) {
      imgEl.src = getServerPreviewUrl(info.saved_name, state.previewPage);
    }

    if (info.total_pages > 1) {
      prefetchNeighborPages(info, state.previewPage);
    }
  }

  $('#btn-prev-page').addEventListener('click', () => {
    if (state.previewPage > 0) {
      state.previewPage -= 1;
      renderPreviewPage();
    }
  });
  $('#btn-next-page').addEventListener('click', () => {
    if (state.uploadedFile && state.previewPage < state.uploadedFile.total_pages - 1) {
      state.previewPage += 1;
      renderPreviewPage();
    }
  });

  $('#btn-clear-file').addEventListener('click', () => {
    cleanupAllLocalPreviewState();
    state.uploadedFile = null;
    $('#file-preview-box').classList.add('hidden');
    $('#btn-clear-file').classList.add('hidden');
    dropZone.classList.remove('hidden');
    $('#btn-submit-file').disabled = true;
    $('#file-pages').value = '';
    setUniformMargins(0);
  });

  $$('.stepper-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = $('#file-copies');
      const next = Math.max(1, Math.min(99, (parseInt(input.value, 10) || 1) + parseInt(btn.dataset.step, 10)));
      input.value = String(next);
    });
  });

  $('#file-print-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = $('#btn-submit-file');
    const info = state.uploadedFile;
    if (!info) {
      toast('请先选择文件', 'error', btn);
      return;
    }

    if (state.pageRangeTimer) {
      clearTimeout(state.pageRangeTimer);
      state.pageRangeTimer = null;
    }

    btn.disabled = true;
    const origText = btn.textContent;
    const setSendPct = (pct) => {
      const n = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
      btn.textContent = `发送中 ${n}%`;
    };
    setSendPct(0);

    let boundTask = null;
    const bindPreUploadProgress = (task) => {
      boundTask = task;
      setSendPct(task.progress || 0);
      task.onProgress = (pct) => setSendPct(pct);
    };

    try {
      const m = getMargins();
      const rawPageRange = $('#file-pages').value.trim();
      const curDpi = getSelectedEffectiveDpi();
      const fd = new FormData();
      let displayFilename = info.filename;
      let effectivePageRange = rawPageRange;
      let directUploadFile = null;
      let resolvedSavedName = null;

      if (info.mode === 'local-office' && state.localFile && state.localOfficePages.length > 0) {
        const indices = parsePageRangeLocal(rawPageRange, info.total_pages);
        const isSubset = indices.length < info.total_pages;
        setSendPct(0);
        directUploadFile = await buildLocalOfficePrintFile(state.localFile, indices, curDpi);
        effectivePageRange = '';
        displayFilename = isSubset ? `${info.filename} (第${rawPageRange}页)` : info.filename;
      } else if (info.type === 'pdf' && state.localFile) {
        const hasTotal = info.total_pages > 0;
        const indices = hasTotal ? parsePageRangeLocal(rawPageRange, info.total_pages) : null;
        const isSubset = Boolean(indices && info.total_pages > 1 && indices.length < info.total_pages);

        if (state.fullSavedName) {
          // 整份 PDF 已提前传完：直接下发，绝不重复上传
          resolvedSavedName = state.fullSavedName;
        } else if (isSubset) {
          const subsetKey = indices.join(',');
          const pu = state.preUpload;
          if (pu && pu.kind === 'subset' && pu.subsetKey === subsetKey && pu.status === 'done' && pu.savedName) {
            resolvedSavedName = pu.savedName;
            effectivePageRange = '';
            displayFilename = `${info.filename} (第${rawPageRange}页)`;
          } else if (pu && pu.kind === 'subset' && pu.subsetKey === subsetKey && (pu.status === 'preparing' || pu.status === 'uploading')) {
            bindPreUploadProgress(pu);
            resolvedSavedName = await pu.promise;
            effectivePageRange = '';
            displayFilename = `${info.filename} (第${rawPageRange}页)`;
          } else {
            // 整份上传尚未完成或之前预传的是其他页码：立刻取消之前的上传，静默裁切/渲染并只发送需要的页面
            abortPreUpload();
            setSendPct(0);
            try {
              directUploadFile = await extractOrRenderPdfSubsetLocal(state.localFile, state.localPdfDoc, indices, curDpi);
              effectivePageRange = '';
              displayFilename = `${info.filename} (第${rawPageRange}页)`;
            } catch (_) {
              directUploadFile = state.localFile;
              effectivePageRange = rawPageRange;
            }
          }
        } else {
          const pu = state.preUpload;
          if (pu && pu.kind === 'full' && (pu.status === 'preparing' || pu.status === 'uploading')) {
            bindPreUploadProgress(pu);
            resolvedSavedName = await pu.promise;
          } else {
            abortPreUpload();
            setSendPct(0);
            directUploadFile = state.localFile;
          }
        }
      } else if (info.type === 'image' && state.localFile) {
        if (state.fullSavedName && (state.localFile.size < 1.5 * 1024 * 1024 || state.fullSavedDpi === curDpi)) {
          resolvedSavedName = state.fullSavedName;
        } else if (
          state.preUpload &&
          state.preUpload.kind === 'full' &&
          (state.localFile.size < 1.5 * 1024 * 1024 || state.preUpload.dpi === curDpi) &&
          (state.preUpload.status === 'preparing' || state.preUpload.status === 'uploading')
        ) {
          bindPreUploadProgress(state.preUpload);
          resolvedSavedName = await state.preUpload.promise;
        } else {
          abortPreUpload();
          setSendPct(0);
          directUploadFile = await optimizeImageForUpload(state.localFile);
        }
      } else {
        resolvedSavedName = info.saved_name;
      }

      if (resolvedSavedName) {
        fd.append('saved_name', resolvedSavedName);
      } else if (directUploadFile) {
        fd.append('file', directUploadFile, directUploadFile.name);
      } else {
        throw new Error('文件尚未准备完成，请稍后重试');
      }

      fd.append('filename', displayFilename);
      fd.append('printer', $('#file-printer').value);
      fd.append('copies', $('#file-copies').value);
      fd.append('page_range', effectivePageRange);
      fd.append('orientation', $('#file-orientation').value);
      fd.append('fit_mode', $('#file-fit').value);
      fd.append('grayscale', isFileGrayscaleSelected() ? 'true' : 'false');
      fd.append('dpi', curDpi);
      fd.append('paper_size', state.filePaperId || 'A4');
      fd.append('media_type', state.fileMediaId || '');
      fd.append('resolution', $('#file-resolution') ? $('#file-resolution').value : '');
      fd.append('duplex', state.fileDuplex || 'one-sided');
      fd.append('margin_top', String(m.top));
      fd.append('margin_bottom', String(m.bottom));
      fd.append('margin_left', String(m.left));
      fd.append('margin_right', String(m.right));

      let resp;
      if (directUploadFile) {
        state.isUploading = true;
        resp = await postFormWithProgress('/api/print/file', fd, (pct) => {
          setSendPct(Math.min(99, pct));
        });
        if (directUploadFile === state.localFile && resp && resp.saved_name) {
          state.fullSavedName = resp.saved_name;
          state.fullSavedDpi = curDpi;
          info.saved_name = resp.saved_name;
          updatePreviewFileInfo();
        }
      } else {
        setSendPct(99);
        resp = await apiFetch('/api/print/file', { method: 'POST', body: fd });
      }

      toast('已提交打印', 'success', btn);
      loadJobs().catch(() => {});
    } catch (err) {
      if (err && err.message !== '上传已取消') {
        toast(err.message, 'error', btn);
      }
    } finally {
      if (boundTask) boundTask.onProgress = null;
      state.isUploading = Boolean(
        state.preUpload && (state.preUpload.status === 'preparing' || state.preUpload.status === 'uploading')
      );
      btn.disabled = !state.uploadedFile;
      btn.textContent = origText;
    }
  });

  // ==================== 文字便签预览与打印 ====================

  function hasNoteContent() {
    return Boolean($('#note-title').value.trim() || $('#note-text').value.trim());
  }

  function clearNotePreviewCache() {
    state.notePreviewCache.forEach((entry) => {
      if (entry && entry.url) URL.revokeObjectURL(entry.url);
    });
    state.notePreviewCache.clear();
  }

  function resetNotePreview(hintText = '输入标题或正文即可预览') {
    if (state.notePreviewAbort) {
      state.notePreviewAbort.abort();
      state.notePreviewAbort = null;
    }
    clearNotePreviewCache();
    state.notePreviewPage = 0;
    state.noteTotalPages = 0;
    $('#note-preview-img').classList.add('hidden');
    $('#note-preview-img').removeAttribute('src');
    $('#note-preview-placeholder').textContent = hintText;
    $('#note-preview-placeholder').classList.remove('hidden');
    $('#note-preview-pager').classList.add('hidden');
    const badge = $('#note-preview-badge');
    badge.className = 'status-pill pill-busy hidden';
    badge.textContent = '';
  }

  function updateNotePreviewBadgeText(totalPages) {
    const notePrinter = $('#note-printer').value || state.defaultPrinter;
    const caps = getPrinterCaps(notePrinter);
    const pItem = getPaperItem(notePrinter, state.notePaperId);
    const badge = $('#note-preview-badge');
    badge.className = 'status-pill pill-ok';
    const dupTag = (caps.supports_duplex && state.noteDuplex && state.noteDuplex !== 'one-sided') ? ' · 双面' : '';
    badge.textContent = `${pItem.short || 'A4'}${dupTag} · 共 ${totalPages} 页`;
  }

  function applyNotePreviewView(url, curPage, totalPages) {
    state.noteTotalPages = totalPages;
    state.notePreviewPage = curPage;

    const imgEl = $('#note-preview-img');
    imgEl.src = url;
    imgEl.classList.remove('hidden');
    $('#note-preview-placeholder').classList.add('hidden');

    updateNotePreviewBadgeText(totalPages);

    const pager = $('#note-preview-pager');
    if (totalPages > 1) {
      pager.classList.remove('hidden');
      $('#note-preview-page-label').textContent = `第 ${curPage + 1} / ${totalPages} 页`;
      $('#btn-note-prev').disabled = curPage <= 0;
      $('#btn-note-next').disabled = curPage >= totalPages - 1;
    } else {
      pager.classList.add('hidden');
    }
  }

  async function renderNotePreview(retryCount = 0) {
    const title = $('#note-title').value.trim();
    const text = $('#note-text').value;
    if (!title && !text.trim()) {
      resetNotePreview();
      return;
    }

    const notePrinter = $('#note-printer').value || state.defaultPrinter;
    const pItem = getPaperItem(notePrinter, state.notePaperId);
    const fontSize = parseInt($('#note-fontsize').value, 10) || 12;
    const reqPage = state.notePreviewPage;
    const cacheKey = `${pItem.id}\u0000${pItem.width_mm}x${pItem.height_mm}\u0000${title}\u0000${fontSize}\u0000${reqPage}\u0000${text}`;
    const cached = state.notePreviewCache.get(cacheKey);
    if (cached) {
      applyNotePreviewView(cached.url, cached.curPage, cached.totalPages);
      return;
    }

    if (state.notePreviewAbort) {
      state.notePreviewAbort.abort();
    }
    const controller = new AbortController();
    state.notePreviewAbort = controller;

    const badge = $('#note-preview-badge');
    badge.className = 'status-pill pill-busy';
    badge.textContent = '渲染预览中...';

    try {
      const res = await fetch('/api/preview/text', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title,
          text,
          font_size: fontSize,
          page: reqPage,
          printer: notePrinter,
          paper_size: pItem.id,
          paper_width_mm: pItem.width_mm,
          paper_height_mm: pItem.height_mm,
        }),
        signal: controller.signal,
      });

      if (controller.signal.aborted || state.notePreviewAbort !== controller) return;

      if (res.status === 401) {
        $('#login-overlay').classList.remove('hidden');
        return;
      }
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `生成预览失败 (${res.status})`);
      }

      const totalPages = Math.max(1, parseInt(res.headers.get('X-Total-Pages') || '1', 10));
      const curPage = Math.max(0, Math.min(parseInt(res.headers.get('X-Current-Page') || '0', 10), totalPages - 1));
      const blob = await res.blob();
      if (controller.signal.aborted || state.notePreviewAbort !== controller) return;

      const url = URL.createObjectURL(blob);
      state.notePreviewCache.set(cacheKey, { url, curPage, totalPages });
      if (state.notePreviewCache.size > 16) {
        const oldestKey = state.notePreviewCache.keys().next().value;
        const oldest = state.notePreviewCache.get(oldestKey);
        if (oldest && oldest.url) URL.revokeObjectURL(oldest.url);
        state.notePreviewCache.delete(oldestKey);
      }

      applyNotePreviewView(url, curPage, totalPages);
    } catch (err) {
      if (
        controller.signal.aborted ||
        state.notePreviewAbort !== controller ||
        (err && err.name === 'AbortError')
      ) {
        return;
      }
      // 遇到临时网络抖动自动静默重试一次，提升弱网/公网预览成功率
      if (retryCount < 1 && hasNoteContent()) {
        setTimeout(() => {
          if (state.notePreviewAbort === controller && hasNoteContent()) {
            renderNotePreview(retryCount + 1);
          }
        }, 450);
        return;
      }
      badge.className = 'status-pill pill-warn';
      badge.textContent = '预览失败';
      toast((err && err.message) || '生成预览失败', 'error', badge);
    }
  }

  function scheduleNotePreview(resetPage = false) {
    if (resetPage) state.notePreviewPage = 0;
    if (state.notePreviewTimer) clearTimeout(state.notePreviewTimer);
    if (!hasNoteContent()) {
      resetNotePreview();
      return;
    }
    const badge = $('#note-preview-badge');
    if (badge.classList.contains('hidden')) {
      badge.className = 'status-pill pill-busy';
      badge.textContent = '渲染预览中...';
    }
    state.notePreviewTimer = setTimeout(() => {
      renderNotePreview();
    }, 320);
  }

  ['#note-title', '#note-text'].forEach((sel) => {
    const el = $(sel);
    el.addEventListener('compositionstart', () => { state.noteComposing = true; });
    el.addEventListener('compositionend', () => {
      state.noteComposing = false;
      scheduleNotePreview(false);
    });
    el.addEventListener('input', () => {
      if (!state.noteComposing) {
        scheduleNotePreview(false);
      }
    });
  });
  $('#note-fontsize').addEventListener('change', () => scheduleNotePreview(true));

  $('#btn-note-prev').addEventListener('click', () => {
    if (state.notePreviewPage > 0) {
      state.notePreviewPage -= 1;
      renderNotePreview();
    }
  });
  $('#btn-note-next').addEventListener('click', () => {
    if (state.notePreviewPage < state.noteTotalPages - 1) {
      state.notePreviewPage += 1;
      renderNotePreview();
    }
  });

  $('#note-print-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = $('#btn-submit-note');
    const title = $('#note-title').value.trim();
    const text = $('#note-text').value;
    if (!title && !text.trim()) {
      toast('请输入标题或正文内容', 'error', btn);
      return;
    }
    btn.disabled = true;
    try {
      await apiFetch('/api/print/text', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title,
          text,
          printer: $('#note-printer').value,
          font_size: parseInt($('#note-fontsize').value, 10) || 12,
          copies: parseInt($('#note-copies').value, 10) || 1,
          grayscale: true,
          paper_size: state.notePaperId || 'A4',
          media_type: state.noteMediaId || '',
          resolution: $('#note-resolution') ? $('#note-resolution').value : '',
          duplex: state.noteDuplex || 'one-sided',
        }),
      });
      toast('已提交打印', 'success', btn);
      loadJobs().catch(() => {});
    } catch (err) {
      toast(err.message, 'error', btn);
    } finally {
      btn.disabled = false;
    }
  });

  // ==================== 任务队列 ====================

  function statusBadge(status) {
    const map = {
      queued: ['排队中', 'pill-muted'],
      printing: ['打印中...', 'pill-warn'],
      completed: ['已完成', 'pill-ok'],
      failed: ['失败', 'pill-err'],
    };
    const [text, cls] = map[status] || [status, 'pill-muted'];
    return `<span class="status-pill ${cls}">${text}</span>`;
  }

  function applyJobs(jobs) {
    const activeCount = jobs.filter((j) => j.status === 'queued' || j.status === 'printing').length;
    const prevActive = state.hasActiveJobs;
    state.hasActiveJobs = activeCount > 0;
    if (prevActive !== state.hasActiveJobs) {
      startAutoRefresh();
    }

    const badge = $('#queue-count');
    badge.textContent = String(activeCount);
    badge.classList.toggle('hidden', activeCount === 0);

    const listEl = $('#jobs-list');
    if (jobs.length === 0) {
      listEl.innerHTML = '<div class="empty-state">暂无打印任务</div>';
      return;
    }

    listEl.innerHTML = '';
    jobs.forEach((job) => {
      const item = document.createElement('div');
      item.className = 'job-item';
      const pageInfo = job.printed_pages ? ` · 实打 ${job.printed_pages} 页` : '';
      const rangeInfo = job.page_range ? ` · 页码 ${job.page_range}` : '';
      const optTags = [];
      if (job.paper_size_label && job.paper_size_label.toUpperCase() !== 'A4') {
        optTags.push(`<span class="job-tag">${escapeHtml(job.paper_size_label)}</span>`);
      }
      if (job.media_type_label && job.media_type_label !== '普通纸') {
        optTags.push(`<span class="job-tag">${escapeHtml(job.media_type_label)}</span>`);
      }
      if (job.is_default_resolution === false && job.resolution_label) {
        optTags.push(`<span class="job-tag">${escapeHtml(job.resolution_label)}</span>`);
      }
      if (job.duplex === 'two-sided-long-edge') {
        optTags.push('<span class="job-tag tag-duplex">长边双面</span>');
      } else if (job.duplex === 'two-sided-short-edge') {
        optTags.push('<span class="job-tag tag-duplex">短边双面</span>');
      }
      if (job.supports_color) {
        optTags.push(job.grayscale
          ? '<span class="job-tag tag-muted">黑白</span>'
          : '<span class="job-tag">彩色</span>');
      }
      item.innerHTML = `
        <div class="job-info">
          <div class="job-title">
            <span>${escapeHtml(job.filename)}</span>
            ${statusBadge(job.status)}
          </div>
          <div class="job-meta">
            <span>打印机：${escapeHtml(job.printer)} · ${job.copies} 份${rangeInfo}${pageInfo}</span>
            ${optTags.join('')}
            <span>· ${escapeHtml(job.created_at)}</span>
          </div>
          ${job.error ? `<div class="job-error">错误：${escapeHtml(job.error)}</div>` : ''}
        </div>
        <div class="job-actions">
          ${job.can_reprint ? `<button type="button" class="btn btn-ghost btn-sm btn-reprint">重打</button>` : ''}
          <button type="button" class="btn btn-danger-ghost btn-sm btn-del">删除</button>
        </div>
      `;

      const reprintBtn = item.querySelector('.btn-reprint');
      if (reprintBtn) {
        reprintBtn.addEventListener('click', async () => {
          try {
            await apiFetch(`/api/jobs/${job.id}/reprint`, { method: 'POST' });
            toast('已提交重新打印', 'success', reprintBtn);
            loadJobs();
          } catch (err) {
            toast(err.message, 'error', reprintBtn);
          }
        });
      }

      const delBtn = item.querySelector('.btn-del');
      delBtn.addEventListener('click', async () => {
        try {
          await apiFetch(`/api/jobs/${job.id}`, { method: 'DELETE' });
          loadJobs();
        } catch (err) {
          toast(err.message, 'error', delBtn);
        }
      });

      listEl.appendChild(item);
    });
  }

  async function loadJobs() {
    const data = await apiFetch('/api/jobs');
    applyJobs(data.jobs || []);
  }

  $('#btn-clear-jobs').addEventListener('click', async (e) => {
    const anchor = e.currentTarget;
    try {
      await apiFetch('/api/jobs', { method: 'DELETE' });
      toast('已清空历史记录', 'success', anchor);
      loadJobs();
    } catch (err) {
      toast(err.message, 'error', anchor);
    }
  });

  function startAutoRefresh() {
    if (state.jobsTimer) clearInterval(state.jobsTimer);
    if (state.printersTimer) clearInterval(state.printersTimer);

    // 智能动态轮询：有活跃任务或在队列页时 3 秒刷新，空闲时放宽至 12 秒，上传期间自动暂停不抢带宽
    const jobsInterval = (state.hasActiveJobs || state.activeTab === 'queue') ? 3000 : 12000;
    state.jobsTimer = setInterval(() => {
      if (!document.hidden && !state.isUploading && $('#login-overlay').classList.contains('hidden')) {
        loadJobs().catch(() => {});
      }
    }, jobsInterval);

    // 打印机状态：15 秒静默刷新一次（点击顶部胶囊可随时强制刷新）
    state.printersTimer = setInterval(() => {
      if (!document.hidden && !state.isUploading && $('#login-overlay').classList.contains('hidden')) {
        loadPrinters().catch(() => {});
      }
    }, 15000);
  }

  // 页面从后台切回前台时立即静默刷新一次打印机与任务状态
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && $('#login-overlay').classList.contains('hidden')) {
      loadPrinters().catch(() => {});
      loadJobs().catch(() => {});
    }
  });

  // ==================== 服务配置表单 ====================

  if ($('#btn-clear-pin')) {
    $('#btn-clear-pin').addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        await apiFetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pin: '' }),
        });
        syncPinFieldUI(false);
        toast('已清空密码，可直接输入新密码或保持免密', 'success', $('#set-pin') || btn);
        if ($('#set-pin')) {
          $('#set-pin').focus();
        }
      } catch (err) {
        toast(err.message, 'error', btn);
      } finally {
        btn.disabled = false;
      }
    });
  }

  $('#settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const defRes = $('#set-default-resolution') ? $('#set-default-resolution').value : '';
    const payload = {
      default_printer: $('#set-default-printer').value,
      default_resolution: defRes,
      default_dpi: resolutionToDpi(defRes),
      default_grayscale: $('#set-default-grayscale').checked,
      watch_folder_enabled: $('#set-watch-enabled').checked,
      watch_folder_path: $('#set-watch-path').value.trim(),
      public_url: $('#set-public-url').value.trim(),
    };
    const pinInput = $('#set-pin');
    const rawPin = (pinInput && !pinInput.classList.contains('hidden')) ? pinInput.value.trim() : '';
    if (rawPin) {
      payload.pin = rawPin;
    }
    const rawToken = $('#set-cf-token').value.trim();
    if (rawToken === 'CLEAR') {
      payload.cloudflared_token = '';
    } else if (rawToken) {
      payload.cloudflared_token = rawToken;
    }

    const saveBtn = $('#settings-form button[type="submit"]');
    try {
      await apiFetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      $('#set-pin').value = '';
      $('#set-cf-token').value = '';
      toast('配置已保存生效', 'success', saveBtn);
      await loadAllData();
    } catch (err) {
      toast(err.message, 'error', saveBtn);
    }
  });

  // 页面首屏渲染完成后在空闲时静默预热缓存离线 PDF 引擎，确保首次选 PDF 即刻秒开本地预览
  setTimeout(() => {
    if (!document.hidden && !state.isUploading) {
      ensurePdfJs().catch(() => {});
    }
  }, 1800);

  enhanceAllSelects();
  checkAuthAndBoot();
})();
