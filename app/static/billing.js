const cfg = document.getElementById("paddle-config");
if (cfg && window.Paddle) {
  const d = cfg.dataset;
  if (d.env !== "production") Paddle.Environment.set("sandbox");
  Paddle.Initialize({ token: d.token });
  document.querySelectorAll("[data-price]").forEach((btn) => btn.addEventListener("click", () =>
    Paddle.Checkout.open({
      items: [{ priceId: btn.dataset.price, quantity: 1 }],
      customer: { email: d.email },
      customData: { ref: d.ref },
      settings: { successUrl: d.success },
    })));
}
