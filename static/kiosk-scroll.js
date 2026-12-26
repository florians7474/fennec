/* A visible, draggable mirror of the real vertical scroll position.
 * No application requests or changes to the content or native scroll state
 * except in response to a scroll-rail gesture or keyboard input. */
(() => {
  const size = 10;
  document.querySelectorAll('.kiosk-scroll').forEach((area, index) => {
    const rail = document.createElement('div');
    const thumb = document.createElement('div');
    rail.className = 'fennec-scroll-rail';
    thumb.className = 'fennec-scroll-thumb';
    if (!area.id) area.id = 'fennec-scroll-area-' + index;
    rail.setAttribute('role', 'scrollbar');
    rail.setAttribute('aria-label', 'Vertical scroll');
    rail.setAttribute('aria-controls', area.id);
    rail.setAttribute('aria-orientation', 'vertical');
    rail.setAttribute('aria-valuemin', '0');
    rail.hidden = true;
    rail.appendChild(thumb);
    document.body.appendChild(rail);

    const initialStyle = getComputedStyle(area);
    const borders = (parseFloat(initialStyle.borderLeftWidth) || 0) +
      (parseFloat(initialStyle.borderRightWidth) || 0);
    const gutter = area.offsetWidth - area.clientWidth - borders;
    if (area.offsetWidth && gutter < size) {
      area.style.paddingRight = ((parseFloat(initialStyle.paddingRight) || 0) + size - gutter) + 'px';
    }

    let scheduled = false, dragging = false, dragOffset = 0;
    let max = 0, height = 0, thumbHeight = 0;
    // Use untransformed layout coordinates so the existing body rotation
    // moves the scroll area and its rail together.
    function origin() {
      let x = area.offsetLeft, y = area.offsetTop;
      for (let p = area.offsetParent; p && p !== document.body; p = p.offsetParent) {
        x += p.offsetLeft + p.clientLeft - p.scrollLeft;
        y += p.offsetTop + p.clientTop - p.scrollTop;
      }
      return [x, y];
    }
    function syncThumb() {
      const travel = Math.max(0, height - thumbHeight);
      thumb.style.top = (max ? travel * area.scrollTop / max : 0) + 'px';
      rail.setAttribute('aria-valuenow', String(Math.round(area.scrollTop)));
    }
    function update() {
      scheduled = false;
      height = area.clientHeight;
      if (!area.getClientRects().length || height <= 0 || !area.offsetWidth) {
        rail.hidden = true;
        return;
      }
      const style = getComputedStyle(area);
      const rightBorder = parseFloat(style.borderRightWidth) || 0;
      const [x, y] = origin();
      rail.style.left = (x + area.offsetWidth - rightBorder - size) + 'px';
      rail.style.top = (y + area.clientTop) + 'px';
      rail.style.height = height + 'px';
      max = Math.max(0, area.scrollHeight - height);
      thumbHeight = Math.min(height, Math.max(12, height * height / Math.max(height, area.scrollHeight)));
      thumb.style.height = thumbHeight + 'px';
      thumb.hidden = !max;
      rail.tabIndex = max ? 0 : -1;
      rail.style.pointerEvents = max ? 'auto' : 'none';
      rail.setAttribute('aria-valuemax', String(max));
      rail.hidden = false;
      syncThumb();
    }
    function schedule() {
      if (!scheduled) {
        scheduled = true;
        requestAnimationFrame(update);
      }
    }
    function position(event) {
      const r = rail.getBoundingClientRect();
      const rot = Number(document.documentElement.dataset.rot || 0);
      if (rot === 90) return r.right - event.clientX;
      if (rot === 270) return event.clientX - r.left;
      // The flipped landscape page has a 180-degree body transform.
      const flipped = getComputedStyle(document.body).transform.startsWith('matrix(-1, 0, 0, -1');
      return flipped ? r.bottom - event.clientY : event.clientY - r.top;
    }
    function move(event) {
      if (max && height > thumbHeight) {
        area.scrollTop = Math.max(0, Math.min(max,
          (position(event) - dragOffset) * max / (height - thumbHeight)));
      }
    }
    rail.addEventListener('pointerdown', event => {
      if (!max || (event.pointerType === 'mouse' && event.button !== 0)) return;
      event.preventDefault();
      const p = position(event);
      const start = (height - thumbHeight) * area.scrollTop / max;
      dragOffset = p >= start && p <= start + thumbHeight ? p - start : thumbHeight / 2;
      dragging = true;
      rail.setPointerCapture(event.pointerId);
      move(event);
    });
    rail.addEventListener('pointermove', event => { if (dragging) move(event); });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      rail.addEventListener(type, () => { dragging = false; });
    }
    rail.addEventListener('keydown', event => {
      const steps = { ArrowUp: -40, ArrowDown: 40, PageUp: -height, PageDown: height,
        Home: -max, End: max };
      if (Object.prototype.hasOwnProperty.call(steps, event.key)) {
        event.preventDefault();
        area.scrollTop += steps[event.key];
      }
    });
    area.addEventListener('scroll', syncThumb, { passive: true });
    window.addEventListener('resize', schedule);
    area.addEventListener('load', schedule, true);
    new ResizeObserver(schedule).observe(area);
    new MutationObserver(schedule).observe(area, {
      childList: true, subtree: true, attributes: true, characterData: true
    });
    schedule();
  });
})();
