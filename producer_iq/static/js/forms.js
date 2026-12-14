/* Filter product choices to the selected carrier. */
(function () {
  const map = JSON.parse(document.getElementById("prodMap")?.textContent || "{}");
  const carrier = document.getElementById("carrier_id"), product = document.getElementById("product_id");
  if (!carrier || !product) return;
  const all = Array.from(product.options).map((o) => o.cloneNode(true));
  const sync = () => {
    const c = carrier.value, cur = product.value;
    product.innerHTML = "";
    all.forEach((o) => { if (!o.value || String(map[o.value]) === c) product.appendChild(o.cloneNode(true)); });
    product.value = Array.from(product.options).some((o) => o.value === cur) ? cur : "";
  };
  carrier.addEventListener("change", sync);
  if (carrier.value) sync();
})();
