import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { api, type Profile, type TokenInfo } from "./api";
import { ProfileFields, readProfile } from "./ProfileFields";

function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!ref.current?.open) ref.current?.showModal();
  }, []);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}>
      <header>
        <h2>{title}</h2>
        <button onClick={() => ref.current?.close()}>Close</button>
      </header>
      {children}
    </dialog>
  );
}

export function ProfileDialog(props: { user: Profile; onClose: () => void; onSaved: (user: Profile) => void }) {
  const [error, setError] = useState("");

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    try {
      props.onSaved(await api<Profile>("/me", "PUT", readProfile(e.currentTarget)));
    } catch (problem) {
      setError((problem as Error).message);
    }
  }

  return (
    <Dialog title="Your profile" onClose={props.onClose}>
      <form onSubmit={save}>
        <ProfileFields profile={props.user} />
        {error && <p role="alert" className="error">{error}</p>}
        <button className="primary">Save changes</button>
      </form>
    </Dialog>
  );
}

/** Cursor speaks HTTP itself. Claude Desktop's config file only starts local programs, so mcp-remote bridges. */
const CONFIGS = {
  Cursor: (url: string, auth: string) => ({ url, headers: { Authorization: auth } }),
  "Claude Desktop": (url: string, auth: string) => ({
    command: "npx",
    args: ["-y", "mcp-remote", url, "--header", "Authorization:${TWIGGY_AUTH}"],
    env: { TWIGGY_AUTH: auth },
  }),
};

export function ConnectDialog({ onClose }: { onClose: () => void }) {
  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [created, setCreated] = useState("");
  const [client, setClient] = useState<keyof typeof CONFIGS>("Cursor");
  const [copied, setCopied] = useState("");
  const server = CONFIGS[client](`${window.location.origin}/mcp`, `Bearer ${created}`);
  const config = JSON.stringify({ mcpServers: { twiggy: server } }, null, 2);

  const refresh = () => api<TokenInfo[]>("/tokens").then(setTokens);
  useEffect(() => {
    refresh();
  }, []);

  async function create() {
    const made = await api<TokenInfo & { token: string }>("/tokens", "POST", { label: "MCP client" });
    setCreated(made.token);
    refresh();
  }

  async function revoke(id: string) {
    await api(`/tokens/${id}`, "DELETE");
    refresh();
  }

  return (
    <Dialog title="Connect an assistant" onClose={onClose}>
      <p>
        Order from Cursor, Claude Desktop or any MCP client. It can search, fill your cart and order.
        It can't change your address, diet or allergies.
      </p>
      {created ? (
        <>
          <p>Copy this now. The token is shown only once.</p>
          <div className="chips" role="group" aria-label="Assistant">
            {(Object.keys(CONFIGS) as (keyof typeof CONFIGS)[]).map((name) => (
              <button key={name} aria-pressed={name === client} onClick={() => setClient(name)}>{name}</button>
            ))}
          </div>
          <pre>{config}</pre>
          <button
            className="primary"
            onClick={() => navigator.clipboard.writeText(config).then(() => setCopied(config))}
          >
            {copied === config ? "Copied" : "Copy configuration"}
          </button>
        </>
      ) : (
        <button className="primary" onClick={create}>Create a token</button>
      )}
      {tokens.length > 0 && (
        <ul className="tokens">
          {tokens.map((t) => (
            <li key={t.id}>
              <span>{t.label}, valid until {new Date(t.expires_at).toLocaleDateString("en-IN")}</span>
              <button onClick={() => revoke(t.id)}>Revoke</button>
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  );
}
