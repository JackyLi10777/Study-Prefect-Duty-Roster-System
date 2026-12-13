"""Local, accessibility-aware motion runtime injected on every NiceGUI page."""

MOTION_HEAD_HTML = """
<script data-sy-runtime="motion-loader">
(() => {
  // Touch operations use the runtime's static/CSS terminal states. They never
  // wait for a heavyweight animation engine or spend layout time tweening icons.
  const load = () => {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches ||
        !matchMedia('(hover: hover) and (pointer: fine)').matches) return;
    const script = document.createElement('script');
    script.src = '/assets/vendor/gsap-3.13.0.min.js';
    script.async = true;
    document.head.append(script);
  };
  const idle = () => {
    if ('requestIdleCallback' in window) requestIdleCallback(load);
    else setTimeout(load, 1500);
  };
  if (document.readyState === 'complete') idle();
  else window.addEventListener('load', idle, {once: true});
})();
</script>
<script defer src="/assets/motion/sing-yin-icon-story-state.js"></script>
<script defer src="/assets/motion/sing-yin-motion.js"></script>
"""
