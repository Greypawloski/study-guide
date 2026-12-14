/* Apply the saved theme before first paint (avoids a flash). */
(function () {
  try {
    var t = localStorage.getItem("piq-theme");
    if (!document.querySelector('meta[name="csrf-token"]') && t) document.documentElement.setAttribute("data-bs-theme", t);
  } catch (e) {}
})();
