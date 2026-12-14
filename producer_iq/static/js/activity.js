(function () {
  document.querySelectorAll(".stepper [data-step]").forEach((b) => b.addEventListener("click", () => {
    const input = b.parentElement.querySelector("input");
    input.value = Math.max(0, (parseInt(input.value, 10) || 0) + parseInt(b.dataset.step, 10));
  }));
  const nav = document.querySelector("[data-nav-date]");
  nav?.addEventListener("change", () => { location.href = "?date=" + encodeURIComponent(nav.value); });
  const clock = document.getElementById("timerClock");
  if (clock) {
    const start = new Date(clock.dataset.start).getTime();
    const tick = () => {
      const s = Math.max(0, Math.floor((Date.now() - start) / 1000));
      clock.textContent = Math.floor(s / 3600) + ":" + String(Math.floor(s / 60) % 60).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
    };
    tick(); setInterval(tick, 1000);
  }
})();
