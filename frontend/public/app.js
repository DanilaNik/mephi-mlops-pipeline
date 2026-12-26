// Версия сборки: __APP_VERSION__
const FIELDS = [
  ["LIMIT_BAL", "Лимит, ₽", 50000], ["SEX", "Пол (1/2)", 2], ["EDUCATION", "Образование (1-4)", 2],
  ["MARRIAGE", "Семейное положение (1-3)", 1], ["AGE", "Возраст", 35],
  ...[1, 2, 3, 4, 5, 6].map(i => [`PAY_${i}`, `Просрочка, мес. ${i} (-2..8)`, 0]),
  ...[1, 2, 3, 4, 5, 6].map(i => [`BILL_AMT${i}`, `Счёт ${i}`, 20000 - i * 1000]),
  ...[1, 2, 3, 4, 5, 6].map(i => [`PAY_AMT${i}`, `Платёж ${i}`, 1500]),
];

const form = document.getElementById("form");
for (const [name, label, value] of FIELDS) {
  const l = document.createElement("label");
  l.textContent = label;
  const input = document.createElement("input");
  Object.assign(input, { name, type: "number", value, required: true, step: "any" });
  l.appendChild(input);
  form.appendChild(l);
}
const submit = document.createElement("button");
submit.textContent = "Оценить риск";
form.appendChild(submit);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = Object.fromEntries(new FormData(form).entries());
  for (const k in body) body[k] = Number(body[k]);
  const box = document.getElementById("result");
  box.style.display = "block";
  try {
    const response = await fetch("/api/predict", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const r = await response.json();
    const risky = r.default_prediction === 1;
    box.className = risky ? "risk" : "ok";
    box.textContent = `${risky ? "Высокий риск дефолта" : "Низкий риск дефолта"}: ` +
      `вероятность ${(r.default_probability * 100).toFixed(1)}% (модель ${r.model_version})`;
  } catch (e) {
    box.className = "risk";
    box.textContent = `Ошибка запроса: ${e.message}`;
  }
});
