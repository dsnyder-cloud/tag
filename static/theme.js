// Runs before the page is drawn, so a chosen theme never flashes the other one first.
// Settings › Appearance keeps the choice in this browser: "light", "dark", or nothing to follow the device.
(function () {
  var choice = null;
  try { choice = localStorage.getItem('tag-theme'); } catch (error) { /* private windows may refuse */ }
  window.tagTheme = {
    get: function () { return choice === 'light' || choice === 'dark' ? choice : 'system'; },
    set: function (value) {
      choice = value === 'light' || value === 'dark' ? value : null;
      try { if (choice) localStorage.setItem('tag-theme', choice); else localStorage.removeItem('tag-theme'); } catch (error) { /* shown for this visit only */ }
      window.tagTheme.apply();
    },
    apply: function () {
      var root = document.documentElement;
      if (choice === 'light' || choice === 'dark') root.dataset.theme = choice; else delete root.dataset.theme;
      var light = choice === 'light' || (choice !== 'dark' && window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches);
      var meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.content = light ? '#fafcfd' : '#0b1116';
    }
  };
  window.tagTheme.apply();
  if (window.matchMedia) window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', window.tagTheme.apply);
})();
