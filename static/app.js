// 仅做“分钟 -> HH:MM”的即时提示；所有功能在禁用 JS 时仍由标准表单 + 服务端渲染完成。
(function () {
  "use strict";

  function hm(value) {
    var n = parseInt(value, 10);
    if (!Number.isFinite(n) || n < 0 || n > 1440) return "";
    var h = Math.floor(n / 60);
    var m = n % 60;
    return String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0");
  }

  function bindHint(input) {
    var hint = input.id
      ? document.querySelector('[data-hm-for="' + input.id + '"]')
      : null;
    if (!hint) {
      var wrap = input.closest(".minute-input-wrap, .inline-input");
      hint = wrap ? wrap.querySelector(".hm-hint") : null;
    }
    if (!hint) return;
    var update = function () {
      var text = hm(input.value);
      hint.textContent = text ? "≈ " + text : "";
    };
    input.addEventListener("input", update);
    update();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("input.minute-input").forEach(bindHint);
  });
})();
