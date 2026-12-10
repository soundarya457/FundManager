// ================= Night mode toggle =================
(function () {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const root = document.documentElement;

  function paint() { btn.textContent = root.getAttribute("data-theme") === "dark" ? "Day mode" : "Night mode"; }
  paint();

  btn.addEventListener("click", () => {
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    try { localStorage.setItem("theme", next); } catch (e) {}
    paint();
  });
})();

// ================= Date field: dd-mm-yyyy =================
(function () {
  const text = document.getElementById("date");
  const picker = document.getElementById("date-picker");
  const btn = document.getElementById("date-btn");
  if (!text) return;

  // Auto-insert dashes while typing: 13112026 -> 13-11-2026
  text.addEventListener("input", () => {
    const d = text.value.replace(/\D/g, "").slice(0, 8);
    let out = d.slice(0, 2);
    if (d.length > 2) out += "-" + d.slice(2, 4);
    if (d.length > 4) out += "-" + d.slice(4);
    text.value = out;
  });

  // Calendar button opens the native picker, then writes back as dd-mm-yyyy
  if (picker && btn) {
    btn.addEventListener("click", () => {
      const m = text.value.match(/^(\d{1,2})-(\d{1,2})-(\d{4})$/);
      if (m) picker.value = `${m[3]}-${m[2].padStart(2, "0")}-${m[1].padStart(2, "0")}`;
      if (picker.showPicker) { try { picker.showPicker(); return; } catch (e) {} }
      picker.focus(); picker.click();
    });
    picker.addEventListener("change", () => {
      if (!picker.value) return;
      const [y, mo, d] = picker.value.split("-");
      text.value = `${d}-${mo}-${y}`;
    });
  }
})();

// ================= Category autocomplete (filters as you type) =================
(function () {
  const input = document.getElementById("category");
  const list = document.getElementById("suggestions");
  if (!input || !list) return;

  let timer = null;

  function hide() { list.hidden = true; list.innerHTML = ""; }

  function show(data) {
    const items = data.items || [];
    list.innerHTML = "";
    if (!items.length) { hide(); return; }

    // Typed text is not an existing category, but similar ones exist: say so
    if (!data.exact && (data.similar || []).length) {
      const note = document.createElement("li");
      note.className = "sugg-note";
      note.textContent = "Similar categories already exist. Pick one, or keep typing to create a new one.";
      note.addEventListener("mousedown", (e) => e.preventDefault());
      list.appendChild(note);
    }
    items.forEach((name) => {
      const li = document.createElement("li");
      li.textContent = name;
      li.addEventListener("mousedown", (e) => {
        e.preventDefault();          // keep focus so blur doesn't fire first
        input.value = name;
        hide();
      });
      list.appendChild(li);
    });
    list.hidden = false;
  }

  async function search() {
    const q = input.value.trim();
    if (!q) { hide(); return; }
    try {
      const res = await fetch("/api/categories?q=" + encodeURIComponent(q));
      show(await res.json());
    } catch (err) { hide(); }
  }

  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 150); });
  input.addEventListener("blur", () => setTimeout(hide, 120));
})();

// ================= Bring the similar-category warning into view =================
(function () {
  const warn = document.getElementById("category-warning");
  if (warn) warn.scrollIntoView({ block: "center" });
})();

// ================= Description guidance follows Income / Expense =================
(function () {
  const hint = document.getElementById("desc-hint");
  const desc = document.getElementById("description");
  const name = document.getElementById("doc-name");
  if (!hint || !desc) return;

  function update() {
    const checked = document.querySelector('input[name="type"]:checked');
    const income = checked && checked.value === "Income";
    hint.textContent = income ? hint.dataset.income : hint.dataset.expense;
    desc.placeholder = income ? desc.dataset.phIncome : desc.dataset.phExpense;
    if (name) name.textContent = "(printed on the " + (income ? "Receipt" : "Payment Voucher") + ")";
  }
  document.querySelectorAll('input[name="type"]').forEach((r) => r.addEventListener("change", update));
  update();
})();

// ================= History: dropdown filters apply as soon as they change =================
document.querySelectorAll("select[data-autosubmit]").forEach((sel) => {
  sel.addEventListener("change", () => sel.form.submit());
});
