"use strict";
const form = document.getElementById("login-form");
const password = document.getElementById("password");
const submit = document.getElementById("login-submit");
const error = document.getElementById("login-error");
// 스크립트가 준비된 뒤에만 로그인 버튼을 켭니다.
submit.disabled = false;
document.getElementById("login-loading").hidden = true;
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  error.textContent = "";
  submit.disabled = true;
  submit.textContent = "확인 중…";
  try {
    const response = await fetch("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ password: password.value }),
    });
    password.value = "";
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "로그인하지 못했습니다. 다시 시도해 주세요.");
    location.replace("/" + location.hash);
  } catch (e) {
    error.textContent = e instanceof TypeError ? "서버에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요." : e.message;
    submit.disabled = false;
    submit.textContent = "로그인";
    password.focus();
  }
});
