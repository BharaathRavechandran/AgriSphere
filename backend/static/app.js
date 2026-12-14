// Confirm destructive actions (works inside Android WebView too).
document.addEventListener("submit", function (e) {
  var msg = e.target.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) e.preventDefault();
});

// Crop form: show the water-need field only for "Other".
(function () {
  var sel = document.getElementById("crop_type");
  var wrap = document.getElementById("water-wrap");
  if (!sel || !wrap) return;
  function sync() { wrap.hidden = sel.value !== "other"; }
  sel.addEventListener("change", sync);
  sync();
})();

// Money form: category only applies to expenses.
(function () {
  var kind = document.getElementById("kind");
  var wrap = document.getElementById("cat-wrap");
  if (!kind || !wrap) return;
  function sync() { wrap.hidden = kind.value !== "expense"; }
  kind.addEventListener("change", sync);
  sync();
})();

// Settings: use GPS to save the farm location (needs the Android app's location permission).
(function () {
  var btn = document.getElementById("geo");
  if (!btn) return;
  btn.addEventListener("click", function () {
    var status = document.getElementById("geo-status");
    if (!navigator.geolocation) { status.textContent = "GPS not available"; return; }
    btn.disabled = true;
    navigator.geolocation.getCurrentPosition(function (p) {
      document.getElementById("lat").value = p.coords.latitude.toFixed(4);
      document.getElementById("lon").value = p.coords.longitude.toFixed(4);
      status.textContent = "📍 " + p.coords.latitude.toFixed(2) + ", " + p.coords.longitude.toFixed(2) + " ✓ (Save)";
      btn.disabled = false;
    }, function () {
      status.textContent = "⚠️ Location permission denied. Choose a district instead.";
      btn.disabled = false;
    }, { timeout: 15000 });
  });
})();
