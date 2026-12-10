(() => {
  const state = {
    printers: [],
    defaultPrinter: '',
    isWindowsLocal: false,
    docFile: null, // { saved_name, filename, size, type, total_pages }
    docPreviewPage: 0,
    imgFile: null,
    jobsTimer: null,
    accountStatus: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ==================== 工具函数 ====================

  function toast(msg, type = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = msg;
    $('#toast-container').appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  function formatBytes(bytes) {
    if (!bytes) return '0 B';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function clampMargin(val) {
    const n = parseFloat(val);
    if (Number.isNaN(n)) return 0;
    return Math.max(0, Math.min(80, Math.round(n * 10) / 10));
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, options);
    if (res.status === 401) {
      $('#login-overlay').classList.remove('hidden');
      throw new Error('请先使用 ForinPrint 账号登录');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `请求失败 (${res.status})`);
    }
    return data;
  }

  // ==================== 初始化与账号鉴权 ====================

  async function checkAuthAndBoot() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }

    try {
      const auth = await fetch('/api/auth/status').then((r) => r.json());
      if (auth.auth_required && !auth.authenticated) {
        if (auth.account_username) {
          $('#login-username').value = auth.account_username;
          $('#login-subtitle').textContent = `请输入与主机绑定的账号 (${auth.account_username}) 密码`;
        }
        $('#login-overlay').classList.remove('hidden');
        return;
      }
      $('#login-overlay').classList.add('hidden');
      await loadAllData();
      startJobsPolling();
    } catch (err) {
      toast('连接 ForinPrint 打印服务失败，请确认服务已启动', 'error');
    }
  }

  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const username = $('#login-username').value.trim();
    const password = $('#login-password').value;
    $('#login-error').classList.add('hidden');
    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password, pin: password }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || '账号或密码错误');
      }
      $('#login-password').value = '';
      $('#login-overlay').classList.add('hidden');
      toast('登录成功', 'success');
      await loadAllData();
      startJobsPolling();
    } catch (err) {
      $('#login-error').textContent = err.message;
      $('#login-error').classList.remove('hidden');
    }
  });

  // ==================== 数据加载 ====================

  async function loadAllData() {
    await Promise.all([
      loadSystemInfo(),
      loadPrinters(),
      loadSettings(),
      loadJobs(),
      loadRecentDocuments(),
    ]);
  }

  async function loadSystemInfo() {
    const info = await apiFetch('/api/system/info');
    $('#host-subtitle').textContent = `${info.device_name || info.hostname} · ${info.os}`;
    state.isWindowsLocal = Boolean(info.is_windows && info.is_localhost);
    updateAccountUI(info.account);

    if (state.isWindowsLocal) {
      $('#windows-native-controls').classList.remove('hidden');
      try {
        const ws = await apiFetch('/api/system/windows-status');
        $('#set-win-autostart').checked = Boolean(ws.autostart_enabled);
      } catch (_) {}
    } else {
      $('#windows-native-controls').classList.add('hidden');
    }
  }

  function updateAccountUI(acc) {
    if (!acc) return;
    state.accountStatus = acc;
    const pill = $('#account-pill');
    const stateText = $('#acc-state-text');
    const channelText = $('#acc-channel-text');
    const errRow = $('#acc-error-row');
    const unbindBtn = $('#btn-unbind');

    if (acc.device_name && !$('#acc-device-name').value) {
      $('#acc-device-name').value = acc.device_name;
    }
    if (acc.cloud_server_url && !$('#acc-cloud-url').value) {
      $('#acc-cloud-url').value = acc.cloud_server_url;
    }

    if (acc.bound) {
      unbindBtn.classList.remove('hidden');
      $('#acc-username').value = acc.username;
      if (acc.mode === 'cloud+lan') {
        if (acc.cloud_connected) {
          pill.className = 'status-pill pill-ok';
          pill.textContent = `账号: ${acc.username} · 云在线`;
          stateText.textContent = `已绑定账号：${acc.username}`;
          channelText.textContent = '云中继已连接 + 局域网自动发现已开启';
        } else {
          pill.className = 'status-pill pill-warn';
          pill.textContent = `账号: ${acc.username} · 局域网`;
          stateText.textContent = `已绑定账号：${acc.username}（云中继重连中）`;
          channelText.textContent = '当前可用局域网自动发现，正在尝试连接云中继...';
        }
      } else {
        pill.className = 'status-pill pill-info';
        pill.textContent = `账号: ${acc.username} · 局域网`;
        stateText.textContent = `已绑定账号：${acc.username}`;
        channelText.textContent = acc.lan_discovery_active
          ? '局域网自动发现已就绪（同 Wi-Fi 手机免网址直连）'
          : '局域网自动发现未启动';
      }
    } else {
      unbindBtn.classList.add('hidden');
      pill.className = 'status-pill pill-muted';
      pill.textContent = '未绑定账号';
      stateText.textContent = '尚未绑定 ForinPrint 账号';
      channelText.textContent = '绑定账号后，手机客户端登录同账号即可自动连接，无需扫码';
    }

    if (acc.cloud_error) {
      errRow.textContent = `云中继提示：${acc.cloud_error}`;
      errRow.classList.remove('hidden');
    } else {
      errRow.classList.add('hidden');
    }
  }

  async function loadPrinters() {
    const data = await apiFetch('/api/printers');
    state.printers = data.printers || [];
    state.defaultPrinter = data.default_printer || '';

    const selects = ['#doc-printer', '#img-printer', '#set-default-printer'];
    selects.forEach((sel) => {
      const el = $(sel);
      const prev = el.value;
      el.innerHTML = '';
      if (state.printers.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = '未检测到可用打印机';
        el.appendChild(opt);
        return;
      }
      state.printers.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.name;
        const tag = p.is_default ? ' [系统默认]' : '';
        opt.textContent = `${p.name}${tag} (${p.status_text})`;
        el.appendChild(opt);
      });
      if (prev && state.printers.some((p) => p.name === prev)) {
        el.value = prev;
      } else if (state.defaultPrinter) {
        el.value = state.defaultPrinter;
      }
    });

    updatePrinterBadge();
  }

  function updatePrinterBadge() {
    const chosenName = $('#doc-printer').value || state.defaultPrinter;
    const p = state.printers.find((x) => x.name === chosenName);
    const badge = $('#printer-badge');
    if (!p) {
      badge.className = 'status-pill pill-err';
      badge.textContent = '未连接打印机';
      return;
    }
    badge.className = `status-pill ${p.is_ready ? 'pill-ok' : 'pill-warn'}`;
    badge.textContent = `${p.name.slice(0, 22)} · ${p.status_text}`;
  }

  $('#doc-printer').addEventListener('change', updatePrinterBadge);
  $('#img-printer').addEventListener('change', updatePrinterBadge);

  async function loadSettings() {
    const s = await apiFetch('/api/settings');
    const dpiStr = String(s.default_dpi || 300);
    const gray = Boolean(s.default_grayscale);

    $('#doc-dpi').value = dpiStr;
    $('#img-dpi').value = dpiStr;
    $('#set-default-dpi').value = dpiStr;

    $('#doc-grayscale').checked = gray;
    $('#img-grayscale').checked = gray;
    $('#set-default-grayscale').checked = gray;

    $('#set-default-printer').value = s.default_printer || state.defaultPrinter;
    $('#acc-device-name').value = s.device_name || '';
    $('#acc-cloud-url').value = s.cloud_server_url || '';
    $('#set-lan-discovery').checked = Boolean(s.lan_discovery_enabled);
    $('#set-watch-enabled').checked = Boolean(s.watch_folder_enabled);
    $('#set-watch-path').value = s.watch_folder_path || '';

    const mt = s.default_margin_top_mm ?? 10;
    const mb = s.default_margin_bottom_mm ?? 10;
    const ml = s.default_margin_left_mm ?? 10;
    const mr = s.default_margin_right_mm ?? 10;

    setScopeMargins('doc', mt, mb, ml, mr);
    setScopeMargins('img', mt, mb, ml, mr);
    $('#set-margin-top').value = mt;
    $('#set-margin-bottom').value = mb;
    $('#set-margin-left').value = ml;
    $('#set-margin-right').value = mr;
  }

  // ==================== 标签切换 ====================

  $$('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      $$('.tab-btn').forEach((b) => b.classList.toggle('active', b === btn));
      $$('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${target}`));
      if (target === 'queue') loadJobs();
      if (target === 'document') loadRecentDocuments();
      if (target === 'settings') loadSystemInfo();
    });
  });

  $('#btn-refresh-all').addEventListener('click', () => {
    loadAllData()
      .then(() => toast('已刷新打印机、账号与任务状态', 'success'))
      .catch((e) => toast(e.message, 'error'));
  });

  // ==================== 四边独立边距逻辑与可视化 A4 预览 ====================

  function getScopeMargins(scope) {
    return {
      top: clampMargin($(`#${scope}-margin-top`).value),
      bottom: clampMargin($(`#${scope}-margin-bottom`).value),
      left: clampMargin($(`#${scope}-margin-left`).value),
      right: clampMargin($(`#${scope}-margin-right`).value),
    };
  }

  function setScopeMargins(scope, top, bottom, left, right) {
    $(`#${scope}-margin-top`).value = top;
    $(`#${scope}-margin-bottom`).value = bottom;
    $(`#${scope}-margin-left`).value = left;
    $(`#${scope}-margin-right`).value = right;
    updatePaperPreview(scope);
  }

  function updatePaperPreview(scope) {
    const sheet = $(`#${scope}-paper-sheet`);
    const frame = $(`#${scope}-margin-frame`);
    const imgEl = $(`#${scope}-preview-img`);
    const readout = $(`#${scope}-margin-readout`);
    if (!sheet || !frame) return;

    const orientation = $(`#${scope}-orientation`).value;
    const fitMode = $(`#${scope}-fit`).value;
    const grayscale = $(`#${scope}-grayscale`).checked;
    const fileInfo = scope === 'doc' ? state.docFile : state.imgFile;

    let isLandscape = orientation === 'landscape';
    if (orientation === 'auto' && fileInfo && fileInfo.width && fileInfo.height) {
      isLandscape = fileInfo.width > fileInfo.height;
    }

    sheet.classList.toggle('landscape', isLandscape);
    const paperWmm = isLandscape ? 297 : 210;
    const paperHmm = isLandscape ? 210 : 297;

    const m = getScopeMargins(scope);
    const topPct = Math.min(44, (m.top / paperHmm) * 100);
    const bottomPct = Math.min(44, (m.bottom / paperHmm) * 100);
    const leftPct = Math.min(44, (m.left / paperWmm) * 100);
    const rightPct = Math.min(44, (m.right / paperWmm) * 100);

    frame.style.top = `${topPct}%`;
    frame.style.bottom = `${bottomPct}%`;
    frame.style.left = `${leftPct}%`;
    frame.style.right = `${rightPct}%`;

    if (imgEl) {
      imgEl.classList.toggle('fit-fill', fitMode === 'fill');
      imgEl.classList.toggle('grayscale', grayscale);
    }

    if (readout) {
      const availW = Math.max(10, Math.round((paperWmm - m.left - m.right) * 10) / 10);
      const availH = Math.max(10, Math.round((paperHmm - m.top - m.bottom) * 10) / 10);
      readout.textContent = `A4 边距：上 ${m.top} · 下 ${m.bottom} · 左 ${m.left} · 右 ${m.right} mm（内容区 ${availW} × ${availH} mm）`;
    }
  }

  ['doc', 'img'].forEach((scope) => {
    const sides = ['top', 'bottom', 'left', 'right'];
    sides.forEach((side) => {
      const input = $(`#${scope}-margin-${side}`);
      input.addEventListener('input', () => {
        if ($(`#${scope}-margin-sync`).checked) {
          const val = input.value;
          sides.forEach((other) => {
            if (other !== side) $(`#${scope}-margin-${other}`).value = val;
          });
        }
        updatePaperPreview(scope);
      });
    });

    $(`#${scope}-orientation`).addEventListener('change', () => updatePaperPreview(scope));
    $(`#${scope}-fit`).addEventListener('change', () => updatePaperPreview(scope));
    $(`#${scope}-grayscale`).addEventListener('change', () => updatePaperPreview(scope));
  });

  $$('.chip-btn[data-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const scope = btn.dataset.scope;
      const v = parseFloat(btn.dataset.preset);
      setScopeMargins(scope, v, v, v, v);
    });
  });

  // 份数加减按钮
  $$('.stepper-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = $(`#${btn.dataset.target}`);
      const next = Math.max(1, Math.min(99, (parseInt(input.value, 10) || 1) + parseInt(btn.dataset.step, 10)));
      input.value = String(next);
    });
  });

  // ==================== 1. 文档上传、最近文档与打印 ====================

  const docDropZone = $('#doc-drop-zone');
  const docInput = $('#doc-file-input');

  docDropZone.addEventListener('click', () => docInput.click());
  docDropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    docDropZone.classList.add('dragover');
  });
  docDropZone.addEventListener('dragleave', () => docDropZone.classList.remove('dragover'));
  docDropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    docDropZone.classList.remove('dragover');
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      uploadAndSelectFile(e.dataTransfer.files[0], 'document');
    }
  });
  docInput.addEventListener('change', () => {
    if (docInput.files && docInput.files[0]) {
      uploadAndSelectFile(docInput.files[0], 'document');
    }
  });

  // ==================== 2. 图片上传与打印 ====================

  const imgDropZone = $('#img-drop-zone');
  const imgInput = $('#img-file-input');

  imgDropZone.addEventListener('click', () => imgInput.click());
  imgDropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    imgDropZone.classList.add('dragover');
  });
  imgDropZone.addEventListener('dragleave', () => imgDropZone.classList.remove('dragover'));
  imgDropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    imgDropZone.classList.remove('dragover');
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      uploadAndSelectFile(e.dataTransfer.files[0], 'image');
    }
  });
  imgInput.addEventListener('change', () => {
    if (imgInput.files && imgInput.files[0]) {
      uploadAndSelectFile(imgInput.files[0], 'image');
    }
  });

  async function uploadAndSelectFile(file, mediaType) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('media_type', mediaType);
    toast(`正在上传并解析 ${file.name}...`);

    try {
      const info = await apiFetch('/api/upload', { method: 'POST', body: fd });
      if (mediaType === 'image') {
        selectImageInfo(info);
      } else {
        selectDocumentInfo(info);
      }
      toast('已就绪，可调节上下左右边距并开始打印', 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      docInput.value = '';
      imgInput.value = '';
    }
  }

  function selectDocumentInfo(info) {
    state.docFile = info;
    state.docPreviewPage = 0;
    docDropZone.classList.add('hidden');
    $('#doc-preview-box').classList.remove('hidden');
    $('#doc-preview-filename').textContent = info.filename;
    const pageDesc = info.total_pages > 0 ? ` · 共 ${info.total_pages} 页` : ' · 打印时自动转换';
    $('#doc-preview-fileinfo').textContent = `${formatBytes(info.size)}${pageDesc}`;
    $('#btn-submit-doc').disabled = false;
    renderDocPreviewPage();
    updatePaperPreview('doc');
  }

  function selectImageInfo(info) {
    state.imgFile = info;
    imgDropZone.classList.add('hidden');
    $('#img-preview-box').classList.remove('hidden');
    $('#img-preview-filename').textContent = info.filename;
    const dim = info.width && info.height ? ` · ${info.width}×${info.height}px` : '';
    $('#img-preview-fileinfo').textContent = `${formatBytes(info.size)}${dim}`;
    $('#btn-submit-img').disabled = false;
    $('#img-preview-img').src = `/api/preview/${encodeURIComponent(info.saved_name)}?page=0&t=${Date.now()}`;
    updatePaperPreview('img');
  }

  function renderDocPreviewPage() {
    const info = state.docFile;
    if (!info) return;
    const imgEl = $('#doc-preview-img');
    const holder = $('#doc-preview-placeholder');
    const pager = $('#doc-preview-pager');

    if (info.type === 'office' || info.type === 'unknown') {
      imgEl.classList.add('hidden');
      pager.classList.add('hidden');
      holder.classList.remove('hidden');
      holder.textContent = '📄 Office 文档已就绪，点击右侧“立即打印文档”后将自动渲染并按边距出纸';
      return;
    }

    holder.classList.add('hidden');
    imgEl.classList.remove('hidden');
    imgEl.src = `/api/preview/${encodeURIComponent(info.saved_name)}?page=${state.docPreviewPage}&t=${Date.now()}`;

    if (info.total_pages > 1) {
      pager.classList.remove('hidden');
      $('#doc-preview-page-label').textContent = `第 ${state.docPreviewPage + 1} / ${info.total_pages} 页`;
      $('#btn-doc-prev-page').disabled = state.docPreviewPage <= 0;
      $('#btn-doc-next-page').disabled = state.docPreviewPage >= info.total_pages - 1;
    } else {
      pager.classList.add('hidden');
    }
  }

  $('#btn-doc-prev-page').addEventListener('click', () => {
    if (state.docPreviewPage > 0) {
      state.docPreviewPage -= 1;
      renderDocPreviewPage();
    }
  });
  $('#btn-doc-next-page').addEventListener('click', () => {
    if (state.docFile && state.docPreviewPage < state.docFile.total_pages - 1) {
      state.docPreviewPage += 1;
      renderDocPreviewPage();
    }
  });

  $('#btn-clear-doc').addEventListener('click', () => {
    state.docFile = null;
    $('#doc-preview-box').classList.add('hidden');
    docDropZone.classList.remove('hidden');
    $('#btn-submit-doc').disabled = true;
    $('#doc-pages').value = '';
  });

  $('#btn-clear-img').addEventListener('click', () => {
    state.imgFile = null;
    $('#img-preview-box').classList.add('hidden');
    imgDropZone.classList.remove('hidden');
    $('#btn-submit-img').disabled = true;
  });

  async function loadRecentDocuments() {
    try {
      const data = await apiFetch('/api/recent-documents');
      const docs = data.documents || [];
      const container = $('#recent-docs-list');
      if (docs.length === 0) {
        container.innerHTML = '<div class="muted small">暂无最近文档记录</div>';
        return;
      }
      container.innerHTML = '';
      docs.forEach((doc) => {
        const el = document.createElement('div');
        el.className = 'recent-item';
        const ext = (doc.filename.split('.').pop() || '').toLowerCase();
        const isOffice = ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'rtf'].includes(ext);
        el.innerHTML = `
          <div>
            <div class="recent-name">📄 ${escapeHtml(doc.filename)}</div>
            <div class="muted small">${formatBytes(doc.size)} · ${escapeHtml(doc.last_printed_at)}</div>
          </div>
          <span class="btn btn-ghost btn-sm">选择</span>
        `;
        el.addEventListener('click', () => {
          selectDocumentInfo({
            saved_name: doc.saved_name,
            filename: doc.filename,
            size: doc.size,
            total_pages: doc.total_pages || 1,
            type: isOffice ? 'office' : (ext === 'pdf' ? 'pdf' : 'text'),
          });
          toast(`已载入最近文档：${doc.filename}`, 'success');
        });
        container.appendChild(el);
      });
    } catch (_) {}
  }

  $('#btn-refresh-recent').addEventListener('click', () => loadRecentDocuments());

  // 提交文档打印
  $('#doc-print-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!state.docFile) {
      toast('请先选择文档', 'error');
      return;
    }
    await submitPrintJob('doc', state.docFile, 'document');
  });

  // 提交图片打印
  $('#img-print-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!state.imgFile) {
      toast('请先选择图片', 'error');
      return;
    }
    await submitPrintJob('img', state.imgFile, 'image');
  });

  async function submitPrintJob(scope, fileInfo, mediaType) {
    const btn = $(`#btn-submit-${scope}`);
    btn.disabled = true;
    const origText = btn.textContent;
    btn.textContent = '⏳ 正在提交打印任务...';

    try {
      const m = getScopeMargins(scope);
      const fd = new FormData();
      fd.append('saved_name', fileInfo.saved_name);
      fd.append('filename', fileInfo.filename);
      fd.append('media_type', mediaType);
      fd.append('printer', $(`#${scope}-printer`).value);
      fd.append('copies', $(`#${scope}-copies`).value);
      fd.append('page_range', scope === 'doc' ? $('#doc-pages').value.trim() : '');
      fd.append('orientation', $(`#${scope}-orientation`).value);
      fd.append('fit_mode', $(`#${scope}-fit`).value);
      fd.append('grayscale', $(`#${scope}-grayscale`).checked ? 'true' : 'false');
      fd.append('dpi', $(`#${scope}-dpi`).value);
      fd.append('margin_top', String(m.top));
      fd.append('margin_bottom', String(m.bottom));
      fd.append('margin_left', String(m.left));
      fd.append('margin_right', String(m.right));
      fd.append('source', state.isWindowsLocal ? 'windows_desktop' : 'web');

      await apiFetch('/api/print/file', { method: 'POST', body: fd });
      toast('已加入打印队列，即将开始出纸！', 'success');
      await Promise.all([loadJobs(), loadRecentDocuments()]);
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = !(scope === 'doc' ? state.docFile : state.imgFile);
      btn.textContent = origText;
    }
  }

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

  async function loadJobs() {
    const data = await apiFetch('/api/jobs');
    const jobs = data.jobs || [];
    const activeCount = jobs.filter((j) => j.status === 'queued' || j.status === 'printing').length;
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
      const typeTag = job.media_type === 'image' ? '🖼️ 图片' : '📄 文档';
      const pageInfo = job.printed_pages ? ` · 实打 ${job.printed_pages} 页` : '';
      const rangeInfo = job.page_range ? ` · 页码 ${job.page_range}` : '';
      const marginInfo =
        job.margin_top !== undefined
          ? ` · 边距 上${job.margin_top}/下${job.margin_bottom}/左${job.margin_left}/右${job.margin_right}mm`
          : '';
      item.innerHTML = `
        <div class="job-info">
          <div class="job-title">
            <span class="status-pill pill-info">${typeTag}</span>
            <span>${escapeHtml(job.filename)}</span>
            ${statusBadge(job.status)}
          </div>
          <div class="job-meta">
            打印机：${escapeHtml(job.printer)} · ${job.copies} 份${rangeInfo}${marginInfo}${pageInfo} · ${job.created_at}
          </div>
          ${job.error ? `<div class="job-error">错误：${escapeHtml(job.error)}</div>` : ''}
        </div>
        <div class="job-actions">
          ${job.can_reprint ? `<button class="btn btn-ghost btn-sm btn-reprint">重打</button>` : ''}
          <button class="btn btn-danger-ghost btn-sm btn-del">删除</button>
        </div>
      `;

      const reprintBtn = item.querySelector('.btn-reprint');
      if (reprintBtn) {
        reprintBtn.addEventListener('click', async () => {
          try {
            await apiFetch(`/api/jobs/${job.id}/reprint`, { method: 'POST' });
            toast('已提交重新打印', 'success');
            loadJobs();
          } catch (err) {
            toast(err.message, 'error');
          }
        });
      }

      item.querySelector('.btn-del').addEventListener('click', async () => {
        try {
          await apiFetch(`/api/jobs/${job.id}`, { method: 'DELETE' });
          loadJobs();
        } catch (err) {
          toast(err.message, 'error');
        }
      });

      listEl.appendChild(item);
    });
  }

  $('#btn-refresh-jobs').addEventListener('click', () => loadJobs());
  $('#btn-clear-jobs').addEventListener('click', async () => {
    try {
      await apiFetch('/api/jobs', { method: 'DELETE' });
      toast('已清空历史记录', 'success');
      loadJobs();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  function startJobsPolling() {
    if (state.jobsTimer) clearInterval(state.jobsTimer);
    state.jobsTimer = setInterval(() => {
      if (!document.hidden && $('#login-overlay').classList.contains('hidden')) {
        loadJobs().catch(() => {});
        apiFetch('/api/account/status')
          .then((acc) => updateAccountUI(acc))
          .catch(() => {});
      }
    }, 4000);
  }

  // ==================== 账号绑定与解除绑定 ====================

  async function doAccountBind(mode) {
    const username = $('#acc-username').value.trim();
    const password = $('#acc-password').value;
    const cloudUrl = $('#acc-cloud-url').value.trim();
    const deviceName = $('#acc-device-name').value.trim();

    if (username.length < 2 || password.length < 4) {
      toast('请输入至少 2 位账号名与 4 位密码', 'error');
      return;
    }

    try {
      const res = await apiFetch('/api/account/bind', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode,
          username,
          password,
          cloud_server_url: cloudUrl,
          device_name: deviceName,
        }),
      });
      $('#acc-password').value = '';
      updateAccountUI(res.status);
      toast(mode === 'register' ? '注册并绑定 ForinPrint 账号成功！' : '绑定 ForinPrint 账号成功！', 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  $('#account-bind-form').addEventListener('submit', (e) => {
    e.preventDefault();
    doAccountBind('login');
  });

  $('#btn-bind-register').addEventListener('click', () => {
    doAccountBind('register');
  });

  $('#btn-unbind').addEventListener('click', async () => {
    try {
      const res = await apiFetch('/api/account/unbind', { method: 'POST' });
      updateAccountUI(res.status);
      toast('已解除账号绑定', 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  // ==================== 打印与 Windows 系统设置 ====================

  $('#settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const payload = {
      device_name: $('#acc-device-name').value.trim() || undefined,
      default_printer: $('#set-default-printer').value,
      default_dpi: parseInt($('#set-default-dpi').value, 10) || 300,
      default_grayscale: $('#set-default-grayscale').checked,
      default_margin_top_mm: clampMargin($('#set-margin-top').value),
      default_margin_bottom_mm: clampMargin($('#set-margin-bottom').value),
      default_margin_left_mm: clampMargin($('#set-margin-left').value),
      default_margin_right_mm: clampMargin($('#set-margin-right').value),
      lan_discovery_enabled: $('#set-lan-discovery').checked,
      watch_folder_enabled: $('#set-watch-enabled').checked,
      watch_folder_path: $('#set-watch-path').value.trim(),
    };

    try {
      await apiFetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      toast('打印设置已保存生效', 'success');
      await loadAllData();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  $('#set-win-autostart').addEventListener('change', async (e) => {
    try {
      await apiFetch('/api/system/autostart', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: e.target.checked }),
      });
      toast(e.target.checked ? '已开启 Windows 开机自启' : '已取消开机自启', 'success');
    } catch (err) {
      e.target.checked = !e.target.checked;
      toast(err.message, 'error');
    }
  });

  $('#btn-win-firewall').addEventListener('click', async () => {
    try {
      const res = await apiFetch('/api/system/firewall', { method: 'POST' });
      toast(res.message || '已触发防火墙放行', 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  checkAuthAndBoot();
})();
