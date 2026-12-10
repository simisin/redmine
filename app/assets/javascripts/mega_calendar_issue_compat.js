(function(window, $) {
  'use strict';

  const script = document.currentScript;
  const route = script && script.dataset.megaCalendarIssuePath;
  if (!$ || !$.ajaxPrefilter || !route || window.redmineMegaCalendarIssueCompat) {
    return;
  }

  const expected = new URL(route, window.location.origin);
  if (expected.origin !== window.location.origin || expected.search || expected.hash) {
    return;
  }

  window.redmineMegaCalendarIssueCompat = true;
  $.ajaxPrefilter(function(options) {
    if (String(options.type).toUpperCase() !== 'GET') {
      return;
    }

    let requested;
    try {
      requested = new URL(options.url, window.location.href);
    } catch (_) {
      return;
    }
    if (requested.origin !== expected.origin || requested.pathname !== expected.pathname ||
        requested.search || requested.hash) {
      return;
    }

    const csrf = document.querySelector('meta[name="csrf-token"]');
    if (!csrf || !csrf.content) {
      return;
    }

    options.type = 'PATCH';
    options.headers = $.extend({}, options.headers, {'X-CSRF-Token': csrf.content});
  });
})(window, window.jQuery);
