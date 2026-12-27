import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, type Profile } from "./api";
import { AuthPage } from "./Auth";
import { Genie } from "./Genie";
import "./styles.css";

function App() {
  const [user, setUser] = useState<Profile | null>();

  useEffect(() => {
    api<Profile>("/me").then(setUser, () => setUser(null));
  }, []);

  if (user === undefined) return null;
  if (user === null) return <AuthPage onDone={setUser} />;
  return <Genie user={user} onUser={setUser} />;
}

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}
