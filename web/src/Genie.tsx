import { useCallback, useEffect, useState } from "react";
import { api, type Cart, type Order, type Profile, watchOrders } from "./api";
import { Chat, type Notice } from "./Chat";
import { CartPanel, OrderCard } from "./Panel";
import { ConnectDialog, ProfileDialog } from "./Dialogs";

const NEWS: Record<string, (o: Order) => string> = {
  ACCEPTED: (o) => `${o.restaurant_name} accepted your order.`,
  PREPARING: (o) => `${o.restaurant_name} is cooking your order now.`,
  OUT_FOR_DELIVERY: () => "Your order is out for delivery.",
  DELIVERED: () => "Delivered. Enjoy your meal!",
  CANCELLED: () => "Your order is cancelled.",
};

export function Genie({ user, onUser }: { user: Profile; onUser: (user: Profile | null) => void }) {
  const [cart, setCart] = useState<Cart>();
  const [order, setOrder] = useState<Order>();
  const [notice, setNotice] = useState<Notice>();
  const [dialog, setDialog] = useState<"profile" | "connect" | null>(null);

  const refreshCart = useCallback(() => api<Cart>("/cart").then(setCart), []);

  useEffect(() => {
    refreshCart();
    api<{ recent_orders: Order[] }>("/orders").then((h) => {
      const latest = h.recent_orders[0];
      if (latest && latest.status !== "DELIVERED") setOrder(latest);
    });
    return watchOrders((status, updated) => {
      setOrder(updated);
      const say = NEWS[status];
      if (say) setNotice({ key: `${updated.order_id}-${status}`, text: say(updated) });
      if (status === "PLACED") refreshCart(); // it may have been placed from another assistant
    });
  }, [refreshCart]);

  async function logout() {
    await api("/auth/logout", "POST").catch(() => undefined);
    onUser(null);
  }

  return (
    <div className="app">
      <header className="bar">
        <p className="brand">Twiggy Genie</p>
        <nav>
          <button onClick={() => setDialog("connect")}>Connect<span className="wide"> an assistant</span></button>
          <button onClick={() => setDialog("profile")}>Profile</button>
          <button onClick={logout}>Log out</button>
        </nav>
      </header>
      <Chat user={user} notice={notice} onCart={setCart} onOrder={setOrder} />
      <aside aria-label="Cart and order">
        {order && <OrderCard order={order} onChange={setOrder} />}
        <CartPanel cart={cart} onChange={setCart} />
      </aside>
      {dialog === "profile" && (
        <ProfileDialog
          user={user}
          onClose={() => setDialog(null)}
          onSaved={(saved) => {
            onUser(saved);
            refreshCart();
            setDialog(null);
          }}
        />
      )}
      {dialog === "connect" && <ConnectDialog onClose={() => setDialog(null)} />}
    </div>
  );
}
