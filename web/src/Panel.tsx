import { useState } from "react";
import { api, type Cart, type CartLine, type Order } from "./api";

const STEPS: [string, string][] = [
  ["PLACED", "Placed"],
  ["ACCEPTED", "Accepted"],
  ["PREPARING", "Cooking"],
  ["OUT_FOR_DELIVERY", "On the way"],
  ["DELIVERED", "Delivered"],
];

const VEG_LABEL = { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" };

export function VegMark({ type }: { type: CartLine["veg_type"] }) {
  return <span className={`veg ${type}`} role="img" aria-label={VEG_LABEL[type]} />;
}

export function CartPanel({ cart, onChange }: { cart?: Cart; onChange: (cart: Cart) => void }) {
  const [error, setError] = useState("");

  async function set(line: CartLine, quantity: number) {
    setError("");
    try {
      onChange(await api<Cart>(`/cart/items/${line.dish_id}`, "PUT", { quantity }));
    } catch (problem) {
      setError((problem as Error).message);
    }
  }

  if (!cart) return null;
  return (
    <section className={cart.items.length ? "card" : "card empty"}>
      <h2>Your cart</h2>
      {cart.items.length === 0 ? (
        <p className="quiet">Nothing here yet. Tell Genie what you'd like.</p>
      ) : (
        <>
          <p className="quiet">{cart.restaurant_name}</p>
          <ul className="lines">
            {cart.items.map((line) => (
              <li key={line.dish_id}>
                <VegMark type={line.veg_type} />
                <span className="dish">
                  {line.name}
                  {line.problems.map((p) => (
                    <em key={p} className="error">{p}</em>
                  ))}
                </span>
                <span className="stepper">
                  <button aria-label={`One less ${line.name}`} onClick={() => set(line, line.quantity - 1)}>−</button>
                  <output>{line.quantity}</output>
                  <button aria-label={`One more ${line.name}`} onClick={() => set(line, line.quantity + 1)}>+</button>
                </span>
                <span className="price">₹{line.line_total}</span>
              </li>
            ))}
          </ul>
          <p className="total">
            <span>Total</span>
            <span className="price">₹{cart.total}</span>
          </p>
          <p className="quiet">
            About {cart.eta_minutes} min to reach you.
            {cart.over_budget && ` Over your usual ₹${cart.budget} budget.`}
            {cart.extra_restrictions.length > 0 && ` For this order: ${cart.extra_restrictions.join(", ")}.`}
          </p>
        </>
      )}
      {error && <p role="alert" className="error">{error}</p>}
    </section>
  );
}

export function OrderCard({ order, onChange }: { order: Order; onChange: (order: Order) => void }) {
  const [error, setError] = useState("");
  const reached = new Map(order.events.map((e) => [e.status, e.at]));

  async function cancel() {
    try {
      onChange(await api<Order>(`/orders/${order.order_id}/cancel`, "POST"));
    } catch (problem) {
      setError((problem as Error).message);
    }
  }

  return (
    <section className="card">
      <h2>{order.status === "CANCELLED" ? "Order cancelled" : "Your order"}</h2>
      <p className="quiet">
        {order.restaurant_name}, ₹{order.total}. {order.items.map((i) => `${i.quantity} × ${i.name}`).join(", ")}
      </p>
      {order.status !== "CANCELLED" && (
        <ol className="steps">
          {STEPS.map(([status, label]) => {
            const at = reached.get(status);
            return (
              <li key={status} className={at ? "reached" : ""} aria-current={status === order.status ? "step" : undefined}>
                {label}
                {at && <time>{new Date(at).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}</time>}
              </li>
            );
          })}
        </ol>
      )}
      {order.cancellable && <button onClick={cancel}>Cancel order</button>}
      {error && <p role="alert" className="error">{error}</p>}
    </section>
  );
}
