"""Otobalaban provider için JavaScript kodları."""

WAREHOUSE_EXTRACTION_JS = r"""() => {
  const norm = (s) => (s||'').replace(/\s+/g,' ').trim();
  const warehouseData = {};
  const productCodes = {};
  const codesById = {};
  const codesByProductCode = {};
  
  try {
    const datatableEl = document.querySelector('ngx-datatable');
    if (datatableEl && datatableEl.__ngContext__) {
      const component = datatableEl.__ngContext__[8];
      if (component && component.rows) {
        const allRows = component.rows;
        const columns = component.columns || [];
        const warehouseColumns = [];

        let stockProp = null;
        try {
          const headerTexts = Array.from(document.querySelectorAll('datatable-header-cell'))
            .map(c => norm((c && c.innerText) ? c.innerText : ''));
          const idx = headerTexts.findIndex(t => t.toLowerCase().includes('stok') && t.toLowerCase().includes('kodu'));
          if (idx >= 0 && columns && columns[idx]) {
            stockProp = columns[idx].prop || columns[idx].name || null;
          }
        } catch (e) { stockProp = null; }

        const pickFirst = (obj, keys) => {
          for (const k of keys) {
            if (!k) continue;
            try {
              const v = obj[k];
              if (v !== null && v !== undefined && String(v).trim()) return v;
            } catch (e) {}
          }
          return '';
        };

        const guessStockCode = (row) => {
          let v = pickFirst(row, ['StockCode','stockCode','STOCKCODE','StokKodu','stokKodu','stok_kodu','StokKod','stokKod']);
          if (v) return v;
          if (stockProp) {
            try {
              const vv = row[stockProp];
              if (vv !== null && vv !== undefined && String(vv).trim()) return vv;
            } catch (e) {}
          }
          try {
            for (const k of Object.keys(row || {})) {
              const kk = String(k || '').toLowerCase();
              if ((kk.includes('stok') && kk.includes('kod')) || kk.includes('stockcode')) {
                const vv = row[k];
                if (vv !== null && vv !== undefined && String(vv).trim()) return vv;
              }
            }
          } catch (e) {}
          return '';
        };
        
        for (let col of columns) {
          if (col.name && (col.name.includes('Depo') || col.name.includes('DEPO') || col.prop && col.prop.includes('Warehouse'))) {
            warehouseColumns.push(col);
          }
        }
        
        for (let row of allRows) {
          const stockCode = guessStockCode(row);
          const productCode = row.ProductCode || row.productCode || '';
          const idVal = row.ID || row.Id || row.id || null;
          const sc = norm(String(stockCode || ''));
          if (!sc) continue;
          if (idVal !== null && idVal !== undefined) {
            const key = norm(String(idVal));
            if (key) codesById[key] = sc;
          }
          if (productCode) {
            const pk = norm(String(productCode));
            if (pk) codesByProductCode[pk] = sc;
          }
          
          const warehouseStocks = [];
          
          for (let col of warehouseColumns) {
            const warehouseName = col.name || col.prop;
            const stockValue = row[col.prop];
            if (stockValue && stockValue > 0) {
              warehouseStocks.push({
                warehouse: warehouseName,
                stock: stockValue
              });
            }
          }
          
          if (warehouseStocks.length > 0) {
            warehouseData[sc] = warehouseStocks;
            productCodes[sc] = sc;
          }
        }
        
        return {warehouseData, productCodes, codesById, codesByProductCode, source: 'angular_component'};
      }
    }
  } catch (e) {
    console.error('Failed to access Angular component:', e);
  }
  
  const warehouseHeaders = [];
  const headerCells = Array.from(document.querySelectorAll('datatable-header-cell'));
  for (const cell of headerCells) {
    const span = cell.querySelector('.warehouseSpan');
    if (span) {
      warehouseHeaders.push(norm(span.textContent));
    }
  }
  
  const rows = Array.from(document.querySelectorAll('datatable-body-row'));
  for (const row of rows) {
    try {
      const codeCell = row.querySelector('.productCode-cell');
      if (!codeCell) continue;
      const productCode = norm(codeCell.textContent);
      if (!productCode) continue;

      try {
        const ctx = row.__ngContext__;
        if (ctx && Array.isArray(ctx)) {
          for (const v of ctx) {
            if (!v || typeof v !== 'object') continue;
            const idVal = (v.ID !== undefined) ? v.ID : ((v.Id !== undefined) ? v.Id : v.id);
            const pcVal = (v.ProductCode !== undefined) ? v.ProductCode : v.productCode;
            if (idVal !== undefined && idVal !== null) {
              const k = norm(String(idVal));
              if (k && !codesById[k]) codesById[k] = productCode;
            }
            if (pcVal !== undefined && pcVal !== null) {
              const k = norm(String(pcVal));
              if (k && !codesByProductCode[k]) codesByProductCode[k] = productCode;
            }
            if ((idVal !== undefined && idVal !== null) || (pcVal !== undefined && pcVal !== null)) break;
          }
        }
      } catch (e) {}
      
      const warehouseCells = Array.from(row.querySelectorAll('.warehouse'));
      const warehouseStocks = [];
      
      for (let i = 0; i < warehouseCells.length && i < warehouseHeaders.length; i++) {
        const cell = warehouseCells[i];
        const img = cell.querySelector('img');
        const src = (img && img.getAttribute('src')) ? String(img.getAttribute('src')) : '';
        const isAvailable = src.includes('Available.png') && !src.includes('NotAvailable.png');
        if (isAvailable) {
          const tooltipDiv = cell.querySelector('[nz-tooltip]');
          let stockVal = 1;
          if (tooltipDiv) {
            const tooltipText = tooltipDiv.getAttribute('nz-tooltip') || tooltipDiv.getAttribute('nztooltiptitle') || '';
            const stockMatch = tooltipText.match(/\d+/);
            if (stockMatch) {
              stockVal = parseInt(stockMatch[0]);
            }
          }
          if (stockVal > 0) {
            warehouseStocks.push({
              warehouse: warehouseHeaders[i],
              stock: stockVal
            });
          }
        }
      }
      
      if (warehouseStocks.length > 0) {
        warehouseData[productCode] = warehouseStocks;
        productCodes[productCode] = productCode;
      }
    } catch (e) {
      continue;
    }
  }
  
  return {warehouseData, productCodes, codesById, codesByProductCode, source: 'dom_fallback'};
}"""

COLLECT_STOCK_CODES_JS = r"""async ({ maxSeconds, expectedCount }) => {
  const norm = (s) => (s||'').replace(/\s+/g,' ').trim();
  const start = Date.now();
  const maxMs = Math.max(1000, Math.floor((maxSeconds || 18) * 1000));
  const want = (expectedCount && expectedCount > 0) ? Math.floor(expectedCount) : 0;
  const out = [];
  const seen = new Set();

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  const pickScroller = () => {
    const cands = [];
    const add = (el) => { if (el && !cands.includes(el)) cands.push(el); };

    add(document.querySelector('.datatable-scroll'));
    add(document.querySelector('ngx-datatable .datatable-scroll'));
    add(document.querySelector('ngx-datatable .datatable-body'));
    add(document.querySelector('ngx-datatable .datatable-body-wrapper'));
    add(document.querySelector('ngx-datatable'));

    const row = document.querySelector('datatable-body-row') || document.querySelector('.productCode-cell');
    if (row) {
      let p = row.parentElement;
      for (let i = 0; i < 8 && p; i++) { add(p); p = p.parentElement; }
    }

    for (const el of cands) {
      try {
        const before = el.scrollTop;
        el.scrollTop = before + 200;
        const after = el.scrollTop;
        if (after !== before) {
          return el;
        }
      } catch (e) {}
    }

    let best = null;
    let bestDelta = 0;
    for (const el of cands) {
      try {
        const d = (el.scrollHeight || 0) - (el.clientHeight || 0);
        if (d > bestDelta) { best = el; bestDelta = d; }
      } catch (e) {}
    }
    return best || document.scrollingElement;
  };

  const scroller = pickScroller();
  if (!scroller) return [];

  const readVisible = () => {
    const cells = Array.from(document.querySelectorAll('datatable-body-row .productCode-cell, .productCode-cell'));
    for (const c of cells) {
      const v = norm(c.textContent);
      if (!v) continue;
      if (!seen.has(v)) {
        seen.add(v);
        out.push(v);
      }
    }
  };

  try {
    if (scroller.scrollTo) scroller.scrollTo(0, 0);
    else scroller.scrollTop = 0;
    try { scroller.dispatchEvent(new Event('scroll', { bubbles: true })); } catch (e) {}
  } catch (e) {}
  await sleep(120);
  readVisible();

  let stable = 0;
  let lastCount = out.length;
  let lastTop = -1;
  while ((Date.now() - start) < maxMs) {
    if (want && out.length >= want) break;
    let prevTop = 0;
    try { prevTop = scroller.scrollTop; } catch (e) { prevTop = 0; }
    const delta = Math.max(380, Math.floor(scroller.clientHeight * 0.95));
    try {
      if (scroller.scrollBy) scroller.scrollBy(0, delta);
      else scroller.scrollTop = prevTop + delta;
      try { scroller.dispatchEvent(new Event('scroll', { bubbles: true })); } catch (e) {}
    } catch (e) {}
    await sleep(120);
    readVisible();
    let curTop = prevTop;
    try { curTop = scroller.scrollTop; } catch (e) { curTop = prevTop; }

    if (out.length === lastCount && curTop === lastTop) stable += 1; else stable = 0;
    lastCount = out.length;
    lastTop = curTop;
    let atBottom = false;
    try {
      atBottom = (scroller.scrollTop + scroller.clientHeight) >= (scroller.scrollHeight - 5);
    } catch (e) { atBottom = false; }

    if (stable >= 10 && atBottom) break;
    if (curTop === prevTop && atBottom) break;
  }
  return out;
}"""

INSTALL_HOOKS_JS = """() => {
  if (window.__sb_caps_installed) return;
  window.__sb_caps_installed = true;
  window.__sb_caps = [];
  const pushCap = (cap) => {
    try {
      window.__sb_caps.push(cap);
      if (window.__sb_caps.length > 50) window.__sb_caps.shift();
    } catch (e) {}
  };

  const origFetch = window.fetch;
  window.fetch = async function(...args) {
    const res = await origFetch.apply(this, args);
    try {
      const url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url);
      if (url && url.includes('/Service/JsonService.svc/')) {
        const clone = res.clone();
        const text = await clone.text();
        pushCap({ url, status: res.status, text });
      }
    } catch (e) {}
    return res;
  };

  const XHROpen = XMLHttpRequest.prototype.open;
  const XHRSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    this.__sb_url = url;
    return XHROpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function(body) {
    this.addEventListener('load', function() {
      try {
        if (this.__sb_url && this.__sb_url.includes('/Service/JsonService.svc/')) {
          pushCap({ url: this.__sb_url, status: this.status, text: this.responseText });
        }
      } catch (e) {}
    });
    return XHRSend.call(this, body);
  };
}"""

CLICK_STOCK_FILTER_JS = """() => {
  const radios = Array.from(document.querySelectorAll('input[type="radio"][name="radio"]'));
  for (const radio of radios) {
    if (radio.value === '2') {
      radio.click();
      return true;
    }
  }
  const stockBtns = Array.from(document.querySelectorAll('.stockOptionsBtn'));
  for (const btn of stockBtns) {
    const text = btn.innerText.toLowerCase();
    if (text.includes('stokta olan')) {
      btn.click();
      return true;
    }
  }
  return false;
}"""

DISPATCH_SEARCH_CLICK_JS = """() => {
  const btn = document.querySelector('div.searchBarB2');
  if (btn) {
    btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
    return true;
  }
  return false;
}"""
