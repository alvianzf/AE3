(function () {
  var btn = document.querySelector('.hamburger');
  var sheet = document.getElementById('fhc-mobile-sheet');
  if (!btn || !sheet) return;
  btn.addEventListener('click', function () {
    var open = !sheet.hasAttribute('hidden');
    if (open) { sheet.setAttribute('hidden', ''); }
    else { sheet.removeAttribute('hidden'); }
    btn.setAttribute('aria-expanded', String(!open));
  });
  sheet.addEventListener('click', function (e) {
    if (e.target.tagName === 'A') {
      sheet.setAttribute('hidden', '');
      btn.setAttribute('aria-expanded', 'false');
    }
  });
})();
