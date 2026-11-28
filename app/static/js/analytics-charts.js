/* Bar charts of the analytics page. Every <canvas data-chart='{...}'> holds its specification as JSON
   (texts already translated and formatted by the server); a data table next to it is the text alternative.
   Colors come from the CSS custom properties of the design system, so the charts follow the light and dark
   theme, including a change of the theme while the page is open. Without Chart.js or this script, the tables remain. */
(function () {
  "use strict";

  if (typeof window.Chart === "undefined") {
    return;
  }

  var charts = [];

  function token(name, fallback) {
    var value = window.getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function build(canvas) {
    var spec;
    try {
      spec = JSON.parse(canvas.getAttribute("data-chart"));
    } catch (error) {
      return null;
    }
    var horizontal = spec.horizontal === true;
    var box = canvas.parentElement;
    if (horizontal) {
      box.style.height = Math.max(8, 3 + spec.labels.length * 2.6) + "rem";
    }
    var accent = token("--accent", "#3346c9");
    var highlight = token("--success", "#17703b");
    var text = token("--text", "#1a1d24");
    var muted = token("--text-muted", "#566070");
    var grid = token("--border", "#d8dce4");
    var colors = spec.labels.map(function (label, index) {
      return index === spec.highlight ? highlight : accent;
    });
    var valueAxis = {
      beginAtZero: spec.min === null,
      title: { display: true, text: spec.axisTitle, color: muted },
      ticks: { color: muted, precision: spec.min === null ? 0 : undefined },
      grid: { color: grid },
    };
    if (spec.min !== null) {
      valueAxis.min = spec.min;
      valueAxis.max = spec.max;
    }
    var categoryAxis = {
      ticks: { color: text },
      grid: { display: false },
    };
    var chart = new window.Chart(canvas, {
      type: "bar",
      data: {
        labels: spec.labels,
        datasets: [
          {
            label: spec.axisTitle,
            data: spec.values,
            backgroundColor: colors,
            borderColor: colors,
            borderWidth: 1,
            borderRadius: 3,
          },
        ],
      },
      options: {
        indexAxis: horizontal ? "y" : "x",
        responsive: true,
        maintainAspectRatio: false,
        scales: horizontal ? { x: valueAxis, y: categoryAxis } : { x: categoryAxis, y: valueAxis },
        plugins: {
          legend: { display: false },
          title: { display: false },
          tooltip: {
            callbacks: {
              label: function (context) {
                return spec.details[context.dataIndex];
              },
            },
          },
        },
      },
    });
    return chart;
  }

  function buildAll() {
    charts.forEach(function (chart) {
      chart.destroy();
    });
    charts = [];
    document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
      var chart = build(canvas);
      if (chart) {
        charts.push(chart);
      }
    });
  }

  buildAll();

  /* Colors are read when a chart is built, so rebuild when the theme changes. */
  new MutationObserver(buildAll).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme"],
  });
  if (window.matchMedia) {
    var query = window.matchMedia("(prefers-color-scheme: dark)");
    if (query.addEventListener) {
      query.addEventListener("change", buildAll);
    }
  }
})();
