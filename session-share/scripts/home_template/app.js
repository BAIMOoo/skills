(function () {
  var rootEl = document.documentElement;
  var prefersReduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  var topbar = document.getElementById('topbar');
  var styleToggleBtn = document.getElementById('style-toggle');
  var themeToggleBtn = document.getElementById('theme-toggle');
  var vtCanvas = document.getElementById('vt-wave');
  var shareToast = document.getElementById('share-toast');

  var defStyle = rootEl.getAttribute('data-default-style') || 'mira';
  var styleKey = 'orca-share-style:' + defStyle + ':' + (location.pathname || '/');
  function isDark() { return rootEl.classList.contains('dark'); }
  function getStyle() { return rootEl.getAttribute('data-style') === 'pixel' ? 'pixel' : 'mira'; }
  function getCanvas2d(cv) { try { return cv && cv.getContext ? cv.getContext('2d') : null; } catch (e) { return null; } }

  // Keep ?style=pixel|mira synchronized across all curated demo links (with file:// sibling fallback)
  function syncDemoLinks() {
    var curStyle = getStyle(), isFile = location.protocol === 'file:';
    var links = document.querySelectorAll('a[data-demo-link="true"]');
    for (var i = 0; i < links.length; i++) {
      var link = links[i];
      var baseHref = link.getAttribute('data-base-href') || link.getAttribute('href') || '';
      if (!baseHref) continue;
      if (!link.hasAttribute('data-base-href')) link.setAttribute('data-base-href', baseHref);
      try {
        if (baseHref.charAt(0) === '/' && baseHref.charAt(1) !== '/' && baseHref.indexOf('\\') === -1) {
          var uRel = new URL(baseHref, 'https://orca.invalid');
          if (uRel.origin !== 'https://orca.invalid') continue;
          uRel.searchParams.set('style', curStyle);
          var safePath = uRel.pathname.replace(/^\/{2,}/, '/');
          var slugM = isFile ? /^\/([A-Za-z0-9_-]{12,64})(?:\/(?:index\.html)?)?$/.exec(safePath) : null;
          var outHref = slugM ? ('../' + slugM[1] + '/index.html' + uRel.search + uRel.hash) : (safePath + uRel.search + uRel.hash);
          if (!slugM) {
            if (outHref.slice(0, 2) === '//') continue;
            if (!isFile && new URL(outHref, location.href).origin !== location.origin) continue;
          }
          link.setAttribute('href', outHref);
        } else {
          var uAbs = new URL(baseHref);
          if ((uAbs.protocol === 'http:' || uAbs.protocol === 'https:') && uAbs.hostname) {
            uAbs.searchParams.set('style', curStyle);
            link.setAttribute('href', uAbs.toString());
          }
        }
      } catch (e) {}
    }
  }

  function updateControls() {
    if (styleToggleBtn) {
      var isPx = getStyle() === 'pixel';
      var sLabel = isPx ? '切换为现代 Mira 风格' : '切换为像素风格';
      styleToggleBtn.setAttribute('aria-pressed', isPx ? 'true' : 'false');
      styleToggleBtn.setAttribute('title', sLabel);
      styleToggleBtn.setAttribute('aria-label', sLabel);
    }
    if (themeToggleBtn) {
      var dark = isDark();
      var tLabel = dark ? '切换为浅色主题' : '切换为深色主题';
      themeToggleBtn.setAttribute('aria-pressed', dark ? 'true' : 'false');
      themeToggleBtn.setAttribute('title', tLabel);
      themeToggleBtn.setAttribute('aria-label', tLabel);
    }
  }

  // Borderless-to-frosted topbar scroll listener
  var scrollTick = false;
  function updateScrollState() {
    scrollTick = false;
    if (topbar) topbar.setAttribute('data-scrolled', (window.scrollY || window.pageYOffset || 0) > 10 ? 'true' : 'false');
  }
  window.addEventListener('scroll', function () {
    if (!scrollTick) { scrollTick = true; window.requestAnimationFrame(updateScrollState); }
  }, { passive: true });
  updateScrollState();
  var brandLink = document.querySelector('.brand-wrap[href="#top"]');
  if (brandLink) {
    brandLink.addEventListener('click', function (ev) {
      ev.preventDefault();
      window.scrollTo({ top: 0, behavior: prefersReduced ? 'auto' : 'smooth' });
      try { if (location.hash) history.replaceState(null, '', location.pathname + location.search); } catch (e) {}
      updateScrollState();
    });
  }

  var toastTimer = null;
  function showToast(msg, ms) {
    if (!shareToast) return;
    shareToast.textContent = msg;
    shareToast.classList.add('open');
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () { shareToast.classList.remove('open'); }, ms || 1600);
  }

  // Transition engine: Mira pixel reactor wave + 3D coin theme wave + rapid-click protection
  var themeSwitchTimer = null, coinFlipTimer = null, iconShrinkTimer = null;
  var activeVt = null, activeRootAnim = null, activeIconAnim = null;
  var fallbackRaf = null, reactorRaf = null, deferredVtRaf = null, deferredVtTimer = null, vtWatchdog = null;
  var transitionSeq = 0, logicalStyle = getStyle(), logicalDark = isDark();
  var cachedGridKey = '', cachedGrid = null, offWaveCanvas = null, trailCanvas = null, prewarmDone = false;

  var POLY_N = 40, POLY_PHI = [], POLY_COS = [], POLY_SIN = [];
  for (var pk = 0; pk < POLY_N; pk++) {
    var pAng = (pk / POLY_N) * Math.PI * 2 - Math.PI;
    POLY_PHI.push(pAng); POLY_COS.push(Math.cos(pAng)); POLY_SIN.push(Math.sin(pAng));
  }

  function flashThemeTransition() {
    rootEl.classList.add('theme-switching');
    window.clearTimeout(themeSwitchTimer);
    themeSwitchTimer = window.setTimeout(function () { rootEl.classList.remove('theme-switching'); }, 240);
  }

  function triggerIconShrink() {
    if (!styleToggleBtn || prefersReduced) return;
    styleToggleBtn.classList.remove('is-shrinking'); void styleToggleBtn.offsetWidth;
    styleToggleBtn.classList.add('is-shrinking');
    window.clearTimeout(iconShrinkTimer);
    iconShrinkTimer = window.setTimeout(function () { iconShrinkTimer = null; if (styleToggleBtn) styleToggleBtn.classList.remove('is-shrinking'); }, 340);
  }
  function syncStyleIconSpin(s, isRetract) {
    var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
    if (!iconEl) return;
    var clS = Math.max(0, Math.min(1, s));
    iconEl.style.transform = 'rotate(' + ((isRetract ? -720 : 720) * clS).toFixed(2) + 'deg) scale(' + (1 - 0.09 * Math.sin(Math.PI * clS)).toFixed(4) + ')';
  }
  function triggerCoinFlip(nextDark) {
    if (!themeToggleBtn || prefersReduced) return;
    themeToggleBtn.classList.remove('is-flipping-dark', 'is-flipping-light'); void themeToggleBtn.offsetWidth;
    themeToggleBtn.classList.add(nextDark ? 'is-flipping-dark' : 'is-flipping-light');
    window.clearTimeout(coinFlipTimer);
    coinFlipTimer = window.setTimeout(function () { themeToggleBtn.classList.remove('is-flipping-dark', 'is-flipping-light'); }, 500);
  }
  function safeSetStorage(k, v) { try { if (window.localStorage) window.localStorage.setItem(k, v); } catch (e) {} }
  function applyStyleDomSync(styleVal) {
    var normalized = styleVal === 'pixel' ? 'pixel' : 'mira';
    if (getStyle() !== normalized) rootEl.setAttribute('data-style', normalized);
    safeSetStorage(styleKey, normalized); updateControls(); syncDemoLinks();
  }
  function applyThemeDomSync(darkVal, triggerCoin) {
    var nextDark = !!darkVal;
    if (isDark() !== nextDark) rootEl.classList.toggle('dark', nextDark);
    rootEl.style.colorScheme = nextDark ? 'dark' : 'light';
    safeSetStorage('orca-share-theme', nextDark ? 'dark' : 'light');
    updateControls(); if (triggerCoin) triggerCoinFlip(nextDark);
  }
  function reconcileLogicalDom() {
    if (getStyle() !== logicalStyle) applyStyleDomSync(logicalStyle);
    if (isDark() !== logicalDark) applyThemeDomSync(logicalDark, false);
  }
  function clearWaveCanvas() {
    var ctx = getCanvas2d(vtCanvas);
    if (ctx) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, vtCanvas.width, vtCanvas.height); }
  }
  function resetTransitionVisuals() {
    var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
    if (iconEl) iconEl.style.transform = '';
    rootEl.removeAttribute('data-vt-wave'); rootEl.removeAttribute('data-vt-dir'); clearWaveCanvas();
  }
  function cancelActiveWave() {
    var wasActive = !!(deferredVtTimer || deferredVtRaf || vtWatchdog || fallbackRaf || reactorRaf || activeRootAnim || activeVt || rootEl.hasAttribute('data-vt-wave') || rootEl.hasAttribute('data-vt-dir'));
    transitionSeq += 1;
    window.clearTimeout(iconShrinkTimer); iconShrinkTimer = null;
    if (styleToggleBtn) styleToggleBtn.classList.remove('is-shrinking');
    window.clearTimeout(deferredVtTimer); deferredVtTimer = null;
    window.cancelAnimationFrame(deferredVtRaf); deferredVtRaf = null;
    window.clearTimeout(vtWatchdog); vtWatchdog = null;
    window.cancelAnimationFrame(fallbackRaf); fallbackRaf = null;
    window.cancelAnimationFrame(reactorRaf); reactorRaf = null;
    if (activeRootAnim) { try { activeRootAnim.cancel(); } catch (e) {} activeRootAnim = null; }
    if (activeIconAnim) { try { activeIconAnim.cancel(); } catch (e) {} activeIconAnim = null; }
    if (activeVt) { var oldVt = activeVt; activeVt = null; try { oldVt.skipTransition(); } catch (e) {} }
    resetTransitionVisuals(); return wasActive;
  }
  function armVtWatchdog(seq, ms) {
    window.clearTimeout(vtWatchdog);
    vtWatchdog = window.setTimeout(function () { vtWatchdog = null; if (seq !== transitionSeq) return; cancelActiveWave(); reconcileLogicalDom(); }, ms);
  }

  function cleanupCompletedVt(seq, vt) {
    if (seq !== transitionSeq || (vt && activeVt && activeVt !== vt)) return;
    var finishedDir = rootEl.getAttribute('data-vt-dir');
    var wasStyleDir = finishedDir === 'to-pixel' || finishedDir === 'to-mira';
    window.clearTimeout(vtWatchdog); vtWatchdog = null;
    window.cancelAnimationFrame(reactorRaf); reactorRaf = null;
    if (activeRootAnim) { try { activeRootAnim.cancel(); } catch (e) {} activeRootAnim = null; }
    if (activeIconAnim) { try { activeIconAnim.cancel(); } catch (e) {} activeIconAnim = null; }
    activeVt = null;
    resetTransitionVisuals();
    reconcileLogicalDom();
    if (wasStyleDir) triggerIconShrink();
  }

  function getReactorPalettes(targetDark) {
    return targetDark
      ? [{ top: '#28303e', back: '#232a36' }, { top: '#202632', back: '#1c222d' }, { top: '#5c8ef2', back: '#4e7de0' }, { top: '#f28670', back: '#e0725c' }, { top: '#56c48e', back: '#48b07d' }, { top: '#9d84f5', back: '#8a70e3' }, { top: '#f2b254', back: '#e09e3e' }, { top: '#6bb8ff', back: '#57a4eb' }, { top: '#eb8bb4', back: '#d9759f' }, { top: '#e6e2d8', back: '#d4cfc3' }]
      : [{ top: '#f3efe6', back: '#ebe6dc' }, { top: '#e5e0d4', back: '#dcd6c8' }, { top: '#3662d4', back: '#2d55bd' }, { top: '#ed7864', back: '#dc6551' }, { top: '#4eb882', back: '#40a672' }, { top: '#876ce8', back: '#765ad6' }, { top: '#f0a442', back: '#de9231' }, { top: '#5ba8f5', back: '#4896e3' }, { top: '#e87aa8', back: '#d66795' }, { top: '#22262e', back: '#1b1e26' }];
  }

  function buildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride) {
    var tile = (typeof tileOverride === 'number' && tileOverride >= 7) ? tileOverride : (vw <= 640 ? 8 : (vw < 900 ? 9 : (vw >= 1600 ? 12 : 10)));
    var ox = typeof anchorX === 'number' ? Math.round(anchorX) - Math.ceil(Math.round(anchorX) / tile) * tile : Math.round(((cx - tile * 0.5) % tile + tile) % tile - tile);
    var oy = typeof anchorY === 'number' ? Math.round(anchorY) - Math.ceil(Math.round(anchorY) / tile) * tile : Math.round(((cy - tile * 0.5) % tile + tile) % tile - tile);
    var iconCol = typeof anchorX === 'number' ? Math.round((Math.round(anchorX) - ox) / tile) : -9999;
    var iconRow = typeof anchorY === 'number' ? Math.round((Math.round(anchorY) - oy) / tile) : -9999;
    var tiles = [];
    for (var y = oy, row = 0; y < vh + tile; y += tile, row++) {
      for (var x = ox, col = 0; x < vw + tile; x += tile, col++) {
        var tx = x + tile * 0.5, ty = y + tile * 0.5, dist = Math.hypot(tx - cx, ty - cy);
        var h = ((col * 73856093) ^ (row * 19349663)) >>> 0, bucket = (h >>> 10) % 100;
        var iconSlot = -1, palIdx = bucket < 26 ? 0 : (bucket < 42 ? 1 : (2 + ((h >>> 18) & 7))), jitter = (((h % 1000) / 1000) - 0.5) * 0.10;
        if (col === iconCol && row === iconRow) { iconSlot = 0; palIdx = 2; jitter = 0; }
        else if (col === iconCol + 1 && row === iconRow) { iconSlot = 1; palIdx = 3; jitter = 0; }
        else if (col === iconCol && row === iconRow + 1) { iconSlot = 2; palIdx = 5; jitter = 0; }
        else if (col === iconCol + 1 && row === iconRow + 1) { iconSlot = 3; palIdx = 4; jitter = 0; }
        var ang = Math.atan2(ty - cy, tx - cx);
        tiles.push({ x: x, y: y, col: col, row: row, iconSlot: iconSlot, dist: dist, angle: ang, cos4A: Math.cos(4 * ang), sin4A: Math.sin(4 * ang), jitter: jitter, basePalIdx: palIdx, palIdx: palIdx, colorRoll: ((h >>> 11) % 1000) / 1000, axis: (col + row + (h & 1)) & 1, trailWeight: palIdx < 2 ? 0.52 : 0.86 });
      }
    }
    tiles.sort(function (a, b) { return a.dist - b.dist; });
    var flipHalf = tile * 8.5, negOffset = flipHalf * 1.5;
    var maxR = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + tile;
    var endR = maxR + 1.4 * flipHalf;
    return { tile: tile, vw: vw, vh: vh, cx: cx, cy: cy, tiles: tiles, flipHalf: flipHalf, negOffset: negOffset, maxR: maxR, endR: endR, totalSpan: negOffset + endR };
  }

  function getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride) {
    var key = Math.round(cx) + ':' + Math.round(cy) + ':' + vw + ':' + vh + ':' + (tileOverride || 0);
    if (cachedGrid && cachedGridKey === key) return cachedGrid;
    cachedGridKey = key;
    cachedGrid = buildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
    return cachedGrid;
  }

  function randomizeAndCoupleGrid(grid, isRetract) {
    var seedA = (((Math.random() * 0x7fffffff) | 0) ^ (Date.now() & 0xffff)) >>> 0;
    var palShift = (seedA >>> 13) % 8, colorReach = grid.maxR * 0.80, rotSign = isRetract ? -1 : 1, TWO_PI = Math.PI * 2;
    for (var i = 0; i < grid.tiles.length; i++) {
      var t = grid.tiles[i];
      if (t.iconSlot >= 0) { t.palIdx = t.iconSlot === 0 ? 2 : (t.iconSlot === 1 ? 3 : (t.iconSlot === 2 ? 5 : 4)); continue; }
      var h = (Math.imul(t.col + (seedA & 255), 73856093) ^ Math.imul(t.row + ((seedA >>> 8) & 255), 19349663) ^ seedA) >>> 0;
      var bucket = (h >>> 10) % 100;
      t.basePalIdx = bucket < 26 ? 0 : (bucket < 42 ? 1 : (2 + ((((h >>> 18) & 7) + palShift) & 7)));
      t.palIdx = t.basePalIdx;
      t.jitter = (((h % 1000) / 1000) - 0.5) * 0.10;
      if (t.dist < colorReach) {
        var sPass = isRetract ? (1 - (t.dist + grid.negOffset) / grid.totalSpan) : ((t.dist + grid.negOffset) / grid.totalSpan);
        var normA = (((t.angle - rotSign * TWO_PI * sPass) + Math.PI) % TWO_PI + TWO_PI) % TWO_PI;
        var streamProb = Math.pow(Math.max(0, 1 - t.dist / colorReach), 0.62);
        if (t.colorRoll < streamProb * (t.basePalIdx >= 2 ? 0.94 : 0.68)) t.palIdx = 2 + (Math.floor(normA / (Math.PI * 0.5)) & 3);
      }
    }
  }

  function prepareTrailCanvas(grid, targetDark) {
    if (!trailCanvas) trailCanvas = document.createElement('canvas');
    if (trailCanvas.width !== grid.vw) trailCanvas.width = grid.vw;
    if (trailCanvas.height !== grid.vh) trailCanvas.height = grid.vh;
    var tCtx = trailCanvas.getContext('2d');
    if (!tCtx) return;
    tCtx.clearRect(0, 0, grid.vw, grid.vh);
    var pals = getReactorPalettes(targetDark), inner = grid.tile - 2;
    for (var i = 0; i < grid.tiles.length; i++) {
      var t = grid.tiles[i];
      tCtx.fillStyle = pals[t.palIdx].back;
      tCtx.globalAlpha = 0.78 * t.trailWeight;
      tCtx.fillRect(t.x + 1, t.y + 1, inner, inner);
    }
    tCtx.globalAlpha = 1;
  }

  function computeWavefront(grid, s, isRetract) {
    var Rwave = -grid.negOffset + (isRetract ? (1 - s) : s) * grid.totalSpan;
    var waveTheta = (isRetract ? -1 : 1) * 2 * Math.PI * s;
    var ampPx = Math.min(grid.tile * 5.6, grid.totalSpan / 33) * Math.min(1, Math.max(0, Rwave / (grid.tile * 16))) * Math.min(1, Math.max(0, (grid.endR - Rwave) / (grid.tile * 14)));
    return { Rwave: Rwave, waveTheta: waveTheta, ampPx: ampPx };
  }

  function buildRootClipKeyframes(grid, isRetract) {
    var K = 36, kfs = new Array(K + 1), zeroPt = grid.cx.toFixed(1) + 'px ' + grid.cy.toFixed(1) + 'px';
    for (var j = 0; j <= K; j++) {
      var s = j / K, wf = computeWavefront(grid, s, isRetract), pts = new Array(POLY_N);
      if (wf.Rwave <= 0) {
        for (var zk = 0; zk < POLY_N; zk++) pts[zk] = zeroPt;
      } else {
        var amp = wf.ampPx >= 0.5 ? wf.ampPx : 0;
        for (var k = 0; k < POLY_N; k++) {
          var rk = amp > 0 ? Math.max(0, wf.Rwave + amp * (-Math.cos(4 * (POLY_PHI[k] - wf.waveTheta)))) : wf.Rwave;
          pts[k] = (grid.cx + rk * POLY_COS[k]).toFixed(1) + 'px ' + (grid.cy + rk * POLY_SIN[k]).toFixed(1) + 'px';
        }
      }
      kfs[j] = { clipPath: 'polygon(' + pts.join(',') + ')', offset: s };
    }
    return kfs;
  }

  function drawReactorFrame(ctx, grid, s, targetDark, isRetract) {
    var vw = grid.vw, vh = grid.vh, tile = grid.tile, tiles = grid.tiles, twoBand = 2 * grid.flipHalf;
    var wf = computeWavefront(grid, s, isRetract), Rwave = wf.Rwave, ampPx = wf.ampPx;
    var innerCut = Rwave - grid.flipHalf - ampPx - tile, maxDist = Rwave + grid.flipHalf + ampPx + tile;
    ctx.globalCompositeOperation = 'source-over'; ctx.globalAlpha = 1; ctx.clearRect(0, 0, vw, vh);
    if (s >= 1) return;
    var envFade = isRetract ? (s >= 0.14 ? 1 : Math.max(0, s / 0.14)) : (s <= 0.72 ? 1 : Math.max(0, 1 - (s - 0.72) / 0.26));
    if (envFade <= 0 && Rwave <= -grid.flipHalf) return;

    var flatBg = targetDark ? '#12151a' : '#f7f5ef', pals = getReactorPalettes(targetDark), inner = tile - 2, safeR = Math.max(1, Rwave), startIdx = 0;
    if (trailCanvas && envFade > 0.01 && innerCut > tile * 2) {
      ctx.globalAlpha = envFade; ctx.drawImage(trailCanvas, 0, 0, vw, vh);
      ctx.globalCompositeOperation = 'destination-in'; ctx.globalAlpha = 1;
      var g = ctx.createRadialGradient(grid.cx, grid.cy, 0, grid.cx, grid.cy, innerCut);
      g.addColorStop(0, 'rgba(0,0,0,0)'); g.addColorStop(0.5, 'rgba(0,0,0,0.45)'); g.addColorStop(0.95, 'rgba(0,0,0,0.92)'); g.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = g; ctx.fillRect(0, 0, vw, vh); ctx.globalCompositeOperation = 'source-over';
      var lo = 0, hi = tiles.length;
      while (lo < hi) { var mid = (lo + hi) >> 1; if (tiles[mid].dist < innerCut - tile) lo = mid + 1; else hi = mid; }
      startIdx = lo;
    }

    var c4w = ampPx > 0 ? Math.cos(4 * wf.waveTheta) : 1, s4w = ampPx > 0 ? Math.sin(4 * wf.waveTheta) : 0;
    for (var i = startIdx; i < tiles.length; i++) {
      var t = tiles[i];
      if (t.dist > maxDist) break;
      if (startIdx > 0 && t.dist < innerCut + tile) ctx.clearRect(t.x, t.y, tile, tile);
      var spiralVal = ampPx > 0 ? -(t.cos4A * c4w + t.sin4A * s4w) : 0;
      var u = ((ampPx > 0 ? (Rwave + ampPx * spiralVal) : Rwave) - t.dist) / twoBand + 0.5 + t.jitter;
      if (u <= 0) continue;
      var pal = pals[t.palIdx];
      if (u >= 1) {
        var radA = Math.min(0.9, Math.min(1, t.dist / safeR) * 0.76 * t.trailWeight * envFade);
        if (radA < 0.03) continue;
        ctx.globalAlpha = radA; ctx.fillStyle = pal.back; ctx.fillRect(t.x + 1, t.y + 1, inner, inner);
      } else if (u < 0.28) {
        var p = u / 0.28, sz = Math.max(2, Math.round(inner * (0.45 + 0.55 * (1 - Math.pow(1 - p, 2))))), off = Math.floor((tile - sz) * 0.5);
        ctx.globalAlpha = Math.min(1, p * 1.15) * envFade; ctx.fillStyle = pal.top; ctx.fillRect(t.x + off, t.y + off, sz, sz);
      } else if (u < 0.72) {
        var f = (u - 0.28) / 0.44, sc = Math.max(0.16, Math.abs(Math.cos(f * Math.PI)));
        var fw = t.axis === 0 ? inner : Math.max(1, Math.round(inner * sc)), fh = t.axis === 0 ? Math.max(1, Math.round(inner * sc)) : inner;
        ctx.globalAlpha = 1; ctx.fillStyle = flatBg; ctx.fillRect(t.x, t.y, tile, tile);
        ctx.fillStyle = f >= 0.5 ? pal.back : pal.top;
        ctx.fillRect(Math.round(t.x + (tile - fw) * 0.5), Math.round(t.y + (tile - fh) * 0.5), fw, fh);
      } else {
        var r = (u - 0.72) / 0.28;
        ctx.globalAlpha = (1 - r) + r * Math.min(0.85, (t.dist / safeR) * 0.76 * t.trailWeight * envFade);
        ctx.fillStyle = pal.back; ctx.fillRect(t.x + 1, t.y + 1, inner, inner);
      }
    }
    ctx.globalAlpha = 1;
  }

  function renderThemeWave(canvas, dir, cx, cy, vw, vh, dpr) {
    canvas.width = Math.max(1, Math.round(vw * dpr)); canvas.height = Math.max(1, Math.round(vh * dpr));
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, vw, vh);
    var grad = typeof ctx.createConicGradient === 'function' ? ctx.createConicGradient(0.25, cx, cy) : ctx.createLinearGradient(0, 0, vw, vh);
    if (dir === 'to-dark') {
      grad.addColorStop(0.0, 'rgba(108, 155, 242, 0.86)'); grad.addColorStop(0.5, 'rgba(147, 118, 242, 0.80)'); grad.addColorStop(1.0, 'rgba(108, 155, 242, 0.86)');
    } else {
      grad.addColorStop(0.0, 'rgba(255, 251, 234, 0.92)'); grad.addColorStop(0.5, 'rgba(245, 191, 78, 0.84)'); grad.addColorStop(1.0, 'rgba(255, 251, 234, 0.92)');
    }
    ctx.fillStyle = grad; ctx.fillRect(0, 0, vw, vh);
  }

  function runReactorTransition(mySeq, dir, cx, cy, vw, vh, targetDark, anchorX, anchorY, tileOverride, applyDomFn) {
    var isRetract = dir === 'to-mira', dur = isRetract ? 1580 : 1680;
    var easeCss = isRetract ? 'cubic-bezier(0.26, 0.08, 0.24, 1)' : 'cubic-bezier(0.28, 0.08, 0.24, 1)';
    var ctx2d = getCanvas2d(vtCanvas);
    if (!ctx2d) {
      resetTransitionVisuals(); flashThemeTransition(); applyDomFn(false); reconcileLogicalDom();
      return;
    }
    if (typeof document.startViewTransition === 'function') {
      try {
        vtCanvas.width = vw; vtCanvas.height = vh; ctx2d.setTransform(1, 0, 0, 1, 0, 0);
        var grid = getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
        randomizeAndCoupleGrid(grid, isRetract); prepareTrailCanvas(grid, targetDark);
        drawReactorFrame(ctx2d, grid, 0, targetDark, isRetract);
        var vt = document.startViewTransition(function () {
          if (mySeq !== transitionSeq) return;
          applyDomFn(true); rootEl.setAttribute('data-vt-wave', 'on');
        });
        if (mySeq !== transitionSeq) { try { vt.skipTransition(); } catch (e) {} return; }
        activeVt = vt; armVtWatchdog(mySeq, dur + 700);
        if (vt.ready) {
          vt.ready.then(function () {
            if (mySeq !== transitionSeq || activeVt !== vt) return;
            var rootAnim = rootEl.animate(buildRootClipKeyframes(grid, isRetract), { duration: dur, delay: 30, easing: easeCss, fill: 'both', pseudoElement: isRetract ? '::view-transition-old(root)' : '::view-transition-new(root)' });
            activeRootAnim = rootAnim;
            var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
            if (iconEl && typeof iconEl.animate === 'function') {
              var kfs = [];
              for (var ik = 0; ik <= 8; ik++) {
                var f = ik / 8;
                kfs.push({ transform: 'rotate(' + ((isRetract ? -720 : 720) * f).toFixed(1) + 'deg) scale(' + (1 - 0.09 * Math.sin(Math.PI * f)).toFixed(4) + ')', offset: f });
              }
              activeIconAnim = iconEl.animate(kfs, { duration: dur, delay: 30, easing: easeCss, fill: 'both' });
            }
            var step = function () {
              if (mySeq !== transitionSeq || activeVt !== vt) return;
              var timing = rootAnim.effect ? rootAnim.effect.getComputedTiming() : null;
              var s = Math.max(0, Math.min(1, timing && typeof timing.progress === 'number' ? timing.progress : 0));
              drawReactorFrame(ctx2d, grid, s, targetDark, isRetract);
              if (s < 1 && rootAnim.playState !== 'finished' && rootAnim.playState !== 'idle') reactorRaf = window.requestAnimationFrame(step);
              else reactorRaf = null;
            };
            reactorRaf = window.requestAnimationFrame(step);
          }).catch(function () { if (mySeq === transitionSeq && activeVt === vt) { cancelActiveWave(); reconcileLogicalDom(); } });
        }
        if (vt.finished) vt.finished.catch(function () {}).then(function () { cleanupCompletedVt(mySeq, vt); });
        return;
      } catch (e) { cancelActiveWave(); applyDomFn(false); reconcileLogicalDom(); return; }
    }

    vtCanvas.width = vw; vtCanvas.height = vh;
    var fGrid = getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
    randomizeAndCoupleGrid(fGrid, isRetract); prepareTrailCanvas(fGrid, targetDark);
    rootEl.setAttribute('data-vt-wave', 'fallback');
    var fDur = isRetract ? 1400 : 1500, swapped = false, t0 = performance.now();
    armVtWatchdog(mySeq, fDur + 700);
    var drawFallback = function (now) {
      if (mySeq !== transitionSeq) return;
      var rawT = Math.min(1, Math.max(0, (now - t0) / fDur));
      var eased = rawT < 0.5 ? 4 * rawT * rawT * rawT : 1 - Math.pow(-2 * rawT + 2, 3) / 2;
      if (!swapped && eased >= (isRetract ? 0.56 : 0.44)) { swapped = true; flashThemeTransition(); applyDomFn(false); }
      syncStyleIconSpin(eased, isRetract);
      drawReactorFrame(ctx2d, fGrid, eased, targetDark, isRetract);
      if (rawT < 1) fallbackRaf = window.requestAnimationFrame(drawFallback);
      else cleanupCompletedVt(mySeq, null);
    };
    fallbackRaf = window.requestAnimationFrame(drawFallback);
  }

  function runDimensionTransition(dir, originEl, targetDark, needsFn, applyDomFn) {
    var hadActive = cancelActiveWave(), mySeq = transitionSeq;
    function launch() {
      if (mySeq !== transitionSeq) return;
      if (typeof needsFn === 'function' && !needsFn()) { reconcileLogicalDom(); return; }
      if (prefersReduced) { applyDomFn(false); reconcileLogicalDom(); return; }
      var vw = rootEl.clientWidth || window.innerWidth || 1280, vh = rootEl.clientHeight || window.innerHeight || 800;
      var cx = vw / 2, cy = vh / 2, anchorX = null, anchorY = null, tileOverride = 0;
      rootEl.setAttribute('data-vt-dir', dir);

      if (dir === 'to-pixel' || dir === 'to-mira') {
        var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
        var sqEl = iconEl ? iconEl.querySelector('.st-sq') : null;
        if (iconEl && iconEl.getBoundingClientRect) {
          var ir = iconEl.getBoundingClientRect();
          if (ir.width > 0) { cx = ir.left + ir.width / 2; cy = ir.top + ir.height / 2; anchorX = ir.left - 1; anchorY = ir.top - 1; }
        }
        if (sqEl && sqEl.getBoundingClientRect) { var sr = sqEl.getBoundingClientRect(); if (sr.width >= 5) tileOverride = Math.round(sr.width) + 2; }
        var rPx = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + 24;
        rootEl.style.setProperty('--vt-x', cx.toFixed(1) + 'px'); rootEl.style.setProperty('--vt-y', cy.toFixed(1) + 'px'); rootEl.style.setProperty('--vt-r', rPx + 'px');
        runReactorTransition(mySeq, dir, cx, cy, vw, vh, targetDark, anchorX, anchorY, tileOverride, applyDomFn);
        return;
      }

      if (originEl && originEl.getBoundingClientRect) {
        var rect = originEl.getBoundingClientRect();
        if (rect.width > 0) { cx = rect.left + rect.width / 2; cy = rect.top + rect.height / 2; }
      }
      var maxR = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + 24;
      rootEl.style.setProperty('--vt-x', cx.toFixed(1) + 'px'); rootEl.style.setProperty('--vt-y', cy.toFixed(1) + 'px'); rootEl.style.setProperty('--vt-r', maxR + 'px');

      if (typeof document.startViewTransition === 'function') {
        try {
          var vt = document.startViewTransition(function () {
            if (mySeq !== transitionSeq) return;
            applyDomFn(true);
            if (getCanvas2d(vtCanvas)) {
              rootEl.setAttribute('data-vt-wave', 'on');
              renderThemeWave(vtCanvas, dir, cx, cy, vw, vh, Math.min(window.devicePixelRatio || 1, 2));
            }
          });
          if (mySeq !== transitionSeq) { try { vt.skipTransition(); } catch (e) {} return; }
          activeVt = vt; armVtWatchdog(mySeq, 1500);
          if (vt.ready && vt.ready.catch) vt.ready.catch(function () { if (mySeq === transitionSeq && activeVt === vt) { cancelActiveWave(); reconcileLogicalDom(); } });
          if (vt.finished) vt.finished.catch(function () {}).then(function () { cleanupCompletedVt(mySeq, vt); });
          return;
        } catch (e) { cancelActiveWave(); applyDomFn(false); reconcileLogicalDom(); return; }
      }

      var ctx = getCanvas2d(vtCanvas);
      if (ctx) {
        var dpr = Math.min(window.devicePixelRatio || 1, 2);
        vtCanvas.width = Math.max(1, Math.round(vw * dpr)); vtCanvas.height = Math.max(1, Math.round(vh * dpr));
        if (!offWaveCanvas) offWaveCanvas = document.createElement('canvas');
        if (getCanvas2d(offWaveCanvas)) {
          renderThemeWave(offWaveCanvas, dir, cx, cy, vw, vh, dpr);
          rootEl.setAttribute('data-vt-wave', 'fallback');
          var dur = 640, swapped = false, t0 = performance.now();
          armVtWatchdog(mySeq, dur + 500);
          var drawStep = function (now) {
            if (mySeq !== transitionSeq) return;
            var rawT = Math.min(1, Math.max(0, (now - t0) / dur)), eased = 1 - Math.pow(1 - rawT, 3);
            if (!swapped && rawT >= 0.36) { swapped = true; flashThemeTransition(); applyDomFn(false); }
            var r = eased * 1.18 * maxR;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.globalCompositeOperation = 'source-over'; ctx.clearRect(0, 0, vw, vh);
            ctx.globalAlpha = rawT > 0.84 ? Math.max(0, 1 - (rawT - 0.84) / 0.16) : 1;
            ctx.drawImage(offWaveCanvas, 0, 0, vw, vh);
            ctx.globalCompositeOperation = 'destination-in';
            var mg = ctx.createRadialGradient(cx, cy, Math.max(0, r - 108), cx, cy, Math.max(2, r + 22));
            mg.addColorStop(0, 'rgba(0,0,0,0)'); mg.addColorStop(0.72, 'rgba(0,0,0,1)'); mg.addColorStop(1, 'rgba(0,0,0,0)');
            ctx.fillStyle = mg; ctx.fillRect(0, 0, vw, vh); ctx.globalAlpha = 1;
            if (rawT < 1) fallbackRaf = window.requestAnimationFrame(drawStep);
            else cleanupCompletedVt(mySeq, null);
          };
          fallbackRaf = window.requestAnimationFrame(drawStep);
          return;
        }
      }
      resetTransitionVisuals(); flashThemeTransition(); applyDomFn(false); reconcileLogicalDom();
    }
    if (hadActive) {
      deferredVtTimer = window.setTimeout(function () {
        deferredVtTimer = null;
        deferredVtRaf = window.requestAnimationFrame(function () { deferredVtRaf = null; launch(); });
      }, 60);
    } else {
      launch();
    }
  }

  function setPageStyle(nextStyle, originEl) {
    var normalized = nextStyle === 'pixel' ? 'pixel' : 'mira';
    if (normalized === logicalStyle) return;
    logicalStyle = normalized;
    runDimensionTransition(
      normalized === 'pixel' ? 'to-pixel' : 'to-mira', originEl || styleToggleBtn, logicalDark,
      function () { return getStyle() !== logicalStyle; },
      function () { applyStyleDomSync(logicalStyle); applyThemeDomSync(logicalDark, false); }
    );
  }

  function setDarkTheme(nextDark, originEl) {
    var darkVal = !!nextDark;
    if (darkVal === logicalDark) return;
    logicalDark = darkVal;
    runDimensionTransition(
      darkVal ? 'to-dark' : 'to-light', originEl || themeToggleBtn, darkVal,
      function () { return isDark() !== logicalDark; },
      function (usedVt) { applyThemeDomSync(logicalDark, !usedVt); applyStyleDomSync(logicalStyle); }
    );
  }

  function prewarmStyleFonts() {
    if (prewarmDone || prefersReduced) return;
    prewarmDone = true;
    try {
      if (document.fonts && typeof document.fonts.forEach === 'function') {
        document.fonts.forEach(function (f) {
          if (f && f.family && f.family.indexOf('OrcaPixelCJK') !== -1 && f.status === 'unloaded' && typeof f.load === 'function') f.load().catch(function () {});
        });
      }
    } catch (e) {}
  }

  updateControls();
  syncDemoLinks();
  if (styleToggleBtn) {
    styleToggleBtn.addEventListener('click', function () { setPageStyle(logicalStyle === 'pixel' ? 'mira' : 'pixel', styleToggleBtn); });
    styleToggleBtn.addEventListener('pointerenter', prewarmStyleFonts, { passive: true });
  }
  if (themeToggleBtn) {
    themeToggleBtn.addEventListener('click', function () { setDarkTheme(!logicalDark, themeToggleBtn); });
  }
  if (!prefersReduced) {
    if (typeof window.requestIdleCallback === 'function') window.requestIdleCallback(prewarmStyleFonts, { timeout: 1200 });
    else window.setTimeout(prewarmStyleFonts, 650);
  }

  // Intercept rapid clicks on topbar toggles during active View Transitions
  document.addEventListener('click', function (e) {
    if (!(activeVt || deferredVtTimer || deferredVtRaf || rootEl.hasAttribute('data-vt-dir') || rootEl.hasAttribute('data-vt-wave'))) return;
    if (e.target !== rootEl && e.target !== document.body) return;
    var x = e.clientX, y = e.clientY;
    var hitRect = function (btn) {
      if (!btn || !btn.getBoundingClientRect) return false;
      var r = btn.getBoundingClientRect();
      return r.width > 0 && x >= r.left - 2 && x <= r.right + 2 && y >= r.top - 2 && y <= r.bottom + 2;
    };
    if (hitRect(styleToggleBtn)) { e.preventDefault(); e.stopPropagation(); setPageStyle(logicalStyle === 'pixel' ? 'mira' : 'pixel', styleToggleBtn); }
    else if (hitRect(themeToggleBtn)) { e.preventDefault(); e.stopPropagation(); setDarkTheme(!logicalDark, themeToggleBtn); }
  }, true);

  // Interactive Hero Reading Stage tabs & redaction toggle
  var stageTabs = Array.prototype.slice.call(document.querySelectorAll('[data-stage-tab]'));
  function selectStageTab(tabName) {
    for (var i = 0; i < stageTabs.length; i++) {
      var t = stageTabs[i], active = t.getAttribute('data-stage-tab') === tabName;
      t.setAttribute('aria-selected', active ? 'true' : 'false');
      t.setAttribute('tabindex', active ? '0' : '-1');
      var panel = document.getElementById(t.getAttribute('aria-controls') || '');
      if (panel) panel.hidden = !active;
    }
  }
  for (var st = 0; st < stageTabs.length; st++) {
    stageTabs[st].addEventListener('click', function () { selectStageTab(this.getAttribute('data-stage-tab')); });
    stageTabs[st].addEventListener('keydown', function (ev) {
      if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
      ev.preventDefault();
      var nextIdx = (stageTabs.indexOf(this) + (ev.key === 'ArrowRight' ? 1 : -1) + stageTabs.length) % stageTabs.length;
      selectStageTab(stageTabs[nextIdx].getAttribute('data-stage-tab'));
      stageTabs[nextIdx].focus();
    });
  }

  var redactBtns = Array.prototype.slice.call(document.querySelectorAll('[data-redact-view]'));
  var redactBlocks = Array.prototype.slice.call(document.querySelectorAll('[data-redact-block]'));
  for (var rb = 0; rb < redactBtns.length; rb++) {
    redactBtns[rb].addEventListener('click', function () {
      var target = this.getAttribute('data-redact-view');
      for (var i = 0; i < redactBtns.length; i++) redactBtns[i].setAttribute('aria-pressed', redactBtns[i].getAttribute('data-redact-view') === target ? 'true' : 'false');
      for (var j = 0; j < redactBlocks.length; j++) redactBlocks[j].hidden = redactBlocks[j].getAttribute('data-redact-block') !== target;
    });
  }

  // Code copy buttons & lightweight zero-CDN syntax highlight
  function fallbackCopyText(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.left = '-9999px'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.focus(); ta.select();
      var ok = document.execCommand && document.execCommand('copy');
      document.body.removeChild(ta);
      return !!ok;
    } catch (e) { return false; }
  }
  function copyTextReliable(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return fallbackCopyText(text); });
    }
    return Promise.resolve(fallbackCopyText(text));
  }
  document.addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-copy]') : null;
    if (!btn) return;
    var block = btn.closest('.code-block'), code = block ? block.querySelector('pre code') : null;
    if (!code) return;
    copyTextReliable(code.textContent || '').then(function (ok) {
      if (!ok) return;
      var span = btn.querySelector('span');
      if (span) span.textContent = '已复制';
      btn.setAttribute('data-copied', 'true');
      showToast('已复制代码', 1400);
      window.clearTimeout(btn._copyTimer);
      btn._copyTimer = window.setTimeout(function () {
        if (span) span.textContent = '复制';
        btn.removeAttribute('data-copied');
      }, 1500);
    });
  });

  var KW = /\b(async|await|break|case|catch|class|const|continue|def|default|elif|else|enum|export|extends|false|finally|for|from|function|if|import|in|interface|let|none|None|null|pass|raise|return|struct|switch|throw|true|True|False|try|type|typeof|var|while|with|yield)\b/g;
  function highlightCode(el) {
    var text = el.textContent || '', tokenRe = /(#[^\n]*|\/\/[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b)/g;
    var frag = document.createDocumentFragment(), last = 0, m;
    function appendKw(chunk) {
      var klast = 0, km; KW.lastIndex = 0;
      while ((km = KW.exec(chunk)) !== null) {
        if (km.index > klast) frag.appendChild(document.createTextNode(chunk.slice(klast, km.index)));
        var s = document.createElement('span'); s.className = 'hl-kw'; s.textContent = km[0]; frag.appendChild(s);
        klast = km.index + km[0].length;
      }
      if (klast < chunk.length) frag.appendChild(document.createTextNode(chunk.slice(klast)));
    }
    while ((m = tokenRe.exec(text)) !== null) {
      if (m.index > last) appendKw(text.slice(last, m.index));
      var tok = m[0], span = document.createElement('span');
      span.className = (tok[0] === '#' || tok.slice(0, 2) === '//') ? 'hl-com' : ((tok[0] === '"' || tok[0] === "'") ? 'hl-str' : 'hl-num');
      span.textContent = tok; frag.appendChild(span);
      last = m.index + tok.length;
    }
    if (last < text.length) appendKw(text.slice(last));
    el.textContent = ''; el.appendChild(frag);
  }
  var codes = document.querySelectorAll('.code-block pre code');
  for (var ci = 0; ci < codes.length; ci++) {
    if ((codes[ci].className || '') !== 'language-text') highlightCode(codes[ci]);
  }
})();
