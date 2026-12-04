// Makes bundled handwriting fonts look less like fonts, and draws hand-made marks.
// Everything is seeded (?seed=N) so renders are reproducible.
//
//   .hw              per-glyph jitter: baseline drift, rotation, scale, ink pressure
//   [data-strike]    hand-drawn strike-through over the element ("line" | "double" | "scribble")
//   [data-circle]    loose, overshooting ellipse around the element
//   [data-underline] wobbly underline
//   [data-tick]      a check mark to the left of the element
// When done, sets window.__READY = true for the renderer.
(function () {
  const params = new URLSearchParams(location.search);
  let state = parseInt(params.get("seed") || "7", 10) >>> 0;
  function rnd() {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  const R = (a, b) => a + (b - a) * rnd();

  // SVG filters shared by all templates: ink wobble and stamp grunge.
  const defs = `
  <svg width="0" height="0" style="position:absolute" aria-hidden="true">
    <filter id="ink" x="-5%" y="-20%" width="110%" height="140%">
      <feTurbulence type="fractalNoise" baseFrequency="0.035" numOctaves="2" seed="${Math.floor(R(1, 99))}" result="t"/>
      <feDisplacementMap in="SourceGraphic" in2="t" scale="1.6" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
    <filter id="grunge" x="-10%" y="-10%" width="120%" height="120%">
      <feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" seed="${Math.floor(R(1, 99))}" result="speck"/>
      <feColorMatrix in="speck" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -2.2 1.95" result="speckMask"/>
      <feTurbulence type="fractalNoise" baseFrequency="0.018" numOctaves="2" seed="${Math.floor(R(1, 99))}" result="blot"/>
      <feColorMatrix in="blot" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -1.8 1.95" result="blotMask"/>
      <feComposite in="SourceGraphic" in2="speckMask" operator="in" result="a"/>
      <feComposite in="a" in2="blotMask" operator="in" result="b"/>
      <feTurbulence type="fractalNoise" baseFrequency="0.05" numOctaves="1" seed="5" result="warp"/>
      <feDisplacementMap in="b" in2="warp" scale="2.5" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
  </svg>`;
  document.body.insertAdjacentHTML("afterbegin", defs);

  function jitterHandwriting() {
    document.querySelectorAll(".hw").forEach((el) => {
      const jit = parseFloat(el.dataset.jitter || "1");
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      const nodes = [];
      while (walker.nextNode()) nodes.push(walker.currentNode);
      let drift = 0;
      let pressure = R(0.85, 1);
      nodes.forEach((node) => {
        const frag = document.createDocumentFragment();
        const parts = node.textContent.split(/(\s+)/);
        parts.forEach((part) => {
          if (!part) return;
          if (/^\s+$/.test(part)) {
            frag.appendChild(document.createTextNode(" "));
            return;
          }
          const word = document.createElement("span");
          word.className = "w";
          for (const ch of part) {
            const c = document.createElement("span");
            c.className = "c";
            c.textContent = ch;
            drift = Math.max(-2.2, Math.min(2.2, drift + R(-0.45, 0.45) * jit));
            pressure = Math.max(0.7, Math.min(1, pressure + R(-0.08, 0.08)));
            const dy = (drift + R(-0.7, 0.7) * jit).toFixed(2);
            const rot = (R(-4.5, 4.5) * jit).toFixed(2);
            const sc = R(0.94, 1.06).toFixed(3);
            const sx = R(-0.4, 0.4).toFixed(2);
            c.style.transform = `translate(${sx}px, ${dy}px) rotate(${rot}deg) scale(${sc})`;
            c.style.opacity = pressure.toFixed(2);
            word.appendChild(c);
          }
          frag.appendChild(word);
        });
        node.parentNode.replaceChild(frag, node);
      });
    });
  }

  // Position of an element relative to its nearest .page ancestor.
  function boxOf(el) {
    const page = el.closest(".page");
    const pr = page.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return { page, x: r.left - pr.left, y: r.top - pr.top, w: r.width, h: r.height };
  }

  function addSvg(page, x, y, w, h, pathD, opts = {}) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "hand-svg");
    svg.setAttribute("width", w);
    svg.setAttribute("height", h);
    svg.style.left = x + "px";
    svg.style.top = y + "px";
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", pathD);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", opts.color || "#1d2f8a");
    path.setAttribute("stroke-width", opts.width || 1.8);
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    path.setAttribute("opacity", opts.opacity || 0.88);
    svg.appendChild(path);
    page.appendChild(svg);
  }

  function inkColor(el) {
    const c = el.dataset.ink;
    if (c === "black") return "#20232b";
    if (c === "red") return "#b3261e";
    return "#1d2f8a";
  }

  function wobblyLine(x0, y0, x1, y1, amp) {
    const mx = (x0 + x1) / 2 + R(-4, 4);
    const my = (y0 + y1) / 2 + R(-amp, amp);
    return `M ${x0.toFixed(1)} ${y0.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${x1.toFixed(1)} ${y1.toFixed(1)}`;
  }

  function drawStrikes() {
    document.querySelectorAll("[data-strike]").forEach((el) => {
      const b = boxOf(el);
      const pad = 6;
      const W = b.w + pad * 2, H = b.h + pad * 2;
      const kind = el.dataset.strike || "line";
      const cy = H / 2 + R(-1.5, 1.5);
      let d = wobblyLine(R(0, 4), cy + R(-2, 2), W - R(0, 4), cy + R(-3, 1), 2);
      if (kind === "double") d += " " + wobblyLine(R(2, 6), cy + 4, W - R(2, 6), cy + R(2, 5), 2);
      if (kind === "scribble") {
        d = `M 2 ${cy}`;
        let x = 2;
        while (x < W - 4) {
          x += R(3, 6);
          d += ` L ${x.toFixed(1)} ${(cy + R(-H * 0.32, H * 0.32)).toFixed(1)}`;
        }
      }
      addSvg(b.page, b.x - pad, b.y - pad, W, H, d, { color: inkColor(el), width: R(1.6, 2.1) });
    });
  }

  function drawCircles() {
    document.querySelectorAll("[data-circle]").forEach((el) => {
      const b = boxOf(el);
      const pad = parseFloat(el.dataset.circle || "8");
      const W = b.w + pad * 2 + 10, H = b.h + pad * 2 + 10;
      const cx = W / 2, cy = H / 2, rx = W / 2 - 5, ry = H / 2 - 5;
      const start = R(0, Math.PI * 2);
      const sweep = Math.PI * 2 * R(1.05, 1.15);
      let d = "";
      const steps = 48;
      for (let i = 0; i <= steps; i++) {
        const t = start + (sweep * i) / steps;
        const k = 1 + R(-0.025, 0.025) + 0.06 * (i / steps);
        const x = cx + Math.cos(t) * rx * k;
        const y = cy + Math.sin(t) * ry * k;
        d += (i === 0 ? "M " : " L ") + x.toFixed(1) + " " + y.toFixed(1);
      }
      addSvg(b.page, b.x - pad - 5, b.y - pad - 5, W, H, d, { color: inkColor(el), width: 1.7 });
    });
  }

  function drawUnderlines() {
    document.querySelectorAll("[data-underline]").forEach((el) => {
      const b = boxOf(el);
      const W = b.w + 12, H = 12;
      const d = wobblyLine(2, 5, W - 2, 5 + R(-2, 2), 2.5);
      addSvg(b.page, b.x - 6, b.y + b.h - 3, W, H, d, { color: inkColor(el), width: 1.6 });
    });
  }

  function drawTicks() {
    document.querySelectorAll("[data-tick]").forEach((el) => {
      const b = boxOf(el);
      const d = `M 2 ${9 + R(-1, 1)} L ${7 + R(-1, 1)} 15 L ${18 + R(-2, 2)} ${R(0, 2)}`;
      addSvg(b.page, b.x - 22, b.y + b.h / 2 - 10, 22, 18, d, { color: inkColor(el), width: 1.9 });
    });
  }

  document.fonts.ready.then(() => {
    jitterHandwriting();
    // Let layout settle after glyph wrapping before measuring boxes.
    requestAnimationFrame(() => {
      drawStrikes();
      drawCircles();
      drawUnderlines();
      drawTicks();
      requestAnimationFrame(() => { window.__READY = true; });
    });
  });
})();
