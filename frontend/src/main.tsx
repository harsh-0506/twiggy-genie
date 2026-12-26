import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { readEvents } from "./stream";
import "./style.css";

type Profile = {
  address: string | null;
  city: string;
  diet: string;
  allergens: string[];
  budget: number;
  latitude: number | null;
  longitude: number | null;
};
type Line = {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
};
type Cart = {
  restaurant_name: string;
  items: Line[];
  total: number | null;
  limit: number;
  issue?: { message: string };
};
type Quote = Cart & {
  destination: Pick<Profile, "city" | "address">;
  eta_minutes: number;
  expires_at: string;
};
type Approval = { reference: string; stage: string; quote: Quote };
type Order = {
  order_id: string;
  status: string;
  can_cancel: boolean;
  restaurant_name: string;
  total: number;
  items: Line[];
  eta_minutes: number;
};
type Dish = {
  id: string;
  name: string;
  restaurant: string;
  price: number;
  eta_minutes: number;
  spice_level: number;
};
type Entry = {
  operation?: string;
  user: string;
  reply: string;
  trace: string[];
  choices: Dish[];
};
const cities = ["Bengaluru", "Pune", "Mumbai", "Chennai", "Delhi", "Hyderabad"];
const diets = ["veg", "jain", "eggetarian", "nonveg"];
const allergens = [
  "peanut",
  "tree_nut",
  "dairy",
  "egg",
  "soy",
  "shellfish",
  "gluten",
];

async function request(
  path: string,
  token = "",
  data?: unknown,
  method = data ? "POST" : "GET",
) {
  const response = await fetch("/api/" + path, {
    method,
    redirect: "error",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: "Bearer " + token } : {}),
    },
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : (detail?.message ?? "Check your details and try again."),
    );
  }
  return response;
}
function fields(form: FormData) {
  const value = (k: string) => String(form.get(k) ?? "").trim();
  return {
    city: value("city"),
    address: value("address"),
    diet: value("diet"),
    budget: Number(value("budget")),
    allergens: form.getAll("allergens"),
    latitude: value("latitude") ? Number(value("latitude")) : null,
    longitude: value("longitude") ? Number(value("longitude")) : null,
  };
}
function Preferences({ profile }: { profile?: Profile }) {
  const [city, setCity] = useState(profile?.city ?? cities[0]);
  return (
    <>
      <div className="pair">
        <label>
          City
          <select
            name="city"
            value={city}
            onChange={(e) => setCity(e.target.value)}
          >
            {cities.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
        <label>
          Diet
          <select name="diet" defaultValue={profile?.diet}>
            {diets.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
      </div>
      <div key={city}>
        <label>
          Delivery address
          <input
            name="address"
            required
            maxLength={500}
            defaultValue={profile?.city === city ? (profile.address ?? "") : ""}
          />
        </label>
        <details>
          <summary>Optional coordinates</summary>
          <div className="pair">
            {(["latitude", "longitude"] as const).map((k) => (
              <label key={k}>
                {k}
                <input
                  name={k}
                  type="number"
                  step="any"
                  defaultValue={
                    profile?.city === city ? (profile[k] ?? "") : ""
                  }
                />
              </label>
            ))}
          </div>
        </details>
      </div>
      <label>
        Budget · ₹
        <input
          type="number"
          name="budget"
          min="1"
          required
          defaultValue={profile?.budget ?? 500}
        />
      </label>
      <fieldset>
        <legend>Exclude allergens</legend>
        {allergens.map((a) => (
          <label key={a}>
            <input
              type="checkbox"
              name="allergens"
              value={a}
              defaultChecked={profile?.allergens.includes(a)}
            />
            {a.replace("_", " ")}
          </label>
        ))}
      </fieldset>
    </>
  );
}

function Lines({ cart }: { cart: Cart }) {
  return (
    <>
      <strong>{cart.restaurant_name}</strong>
      {cart.items.map((i) => (
        <p className="row" key={i.dish_id}>
          <span>
            {i.quantity} × {i.name} · ₹{i.unit_price}
          </span>
          <b>₹{i.line_total}</b>
        </p>
      ))}
      <hr />
      <div className="row">
        <b>Total</b>
        <strong>
          {cart.total === null ? "Unavailable" : "₹" + cart.total}
        </strong>
      </div>
      {cart.issue && <p role="alert">{cart.issue.message}</p>}
    </>
  );
}

function App() {
  const [token, setToken] = useState("");
  const [signup, setSignup] = useState(false);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [profile, setProfile] = useState<Profile>();
  const [cart, setCart] = useState<Cart>();
  const [orders, setOrders] = useState<Order[]>([]);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [approval, setApproval] = useState<Approval>();
  const conversation = useRef<string>(undefined);
  const box = useRef<HTMLInputElement>(null);
  const log = useRef<HTMLDivElement>(null);
  async function refresh(key: string) {
    const [c, o] = await Promise.all(
      ["cart", "orders"].map(async (path) => (await request(path, key)).json()),
    );
    setCart(c);
    setOrders(o);
  }
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [entries, approval]);
  useEffect(() => {
    if (
      !token ||
      busy ||
      !orders.some((o) => !["DELIVERED", "CANCELLED"].includes(o.status))
    )
      return;
    let active = true;
    const timer = setInterval(async () => {
      try {
        const list = await (await request("orders", token)).json();
        if (active) setOrders(list);
      } catch {
        if (active) setError("Status unavailable. Refresh or sign in again.");
      }
    }, 10000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [token, busy, orders]);
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(
        e instanceof Error && !(e instanceof SyntaxError)
          ? e.message
          : "Interrupted response. Check your orders.",
      );
    } finally {
      setBusy(false);
    }
  }
  function account(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    void run(async () => {
      if (token) {
        const result = await request("me", token, fields(form), "PATCH");
        setProfile((await result.json()).profile);
        setEditing(false);
        setApproval(undefined);
      } else {
        const credentials = {
          email: form.get("email"),
          password: form.get("password"),
        };
        if (signup)
          await request("auth/signup", "", {
            ...credentials,
            profile: fields(form),
          });
        const key = (
          await (await request("auth/login", "", credentials)).json()
        ).token;
        setProfile((await (await request("me", key)).json()).profile);
        setToken(key);
        await refresh(key);
        return;
      }
      await refresh(token);
    });
  }
  function send(message: string, action?: "approve" | "decline" | "edit") {
    if (busy || !message.trim()) return;
    if (
      !action &&
      approval &&
      /^(yes|approve|confirm)[.!]?$/i.test(message.trim())
    )
      action = "approve";
    const current: Entry = { user: message, trace: [], reply: "", choices: [] };
    setEntries((old) => [...old.slice(-29), current]);
    setApproval(undefined);
    void run(async () => {
      let quote: Quote | undefined, pending: Approval | undefined;
      try {
        const r = await request("chat", token, {
          message,
          conversation: conversation.current,
          action,
          reference: action ? approval?.reference : undefined,
        });
        for await (const event of readEvents(r.body!)) {
          switch (event.type) {
            case "conversation":
              conversation.current = event.conversation;
              break;
            case "text":
              current.reply += event.text;
              break;
            case "tool_start":
              current.trace = [
                ...current.trace,
                event.name + " " + JSON.stringify(event.arguments),
              ];
              break;
            case "tool_result":
              current.trace = [
                ...current.trace.slice(0, -1),
                current.trace.at(-1) +
                  " · " +
                  event.code +
                  " · " +
                  event.duration_ms +
                  " ms",
              ];
              break;
            case "usage":
              current.trace.push("Groq · " + event.total_tokens + " tokens");
              break;
            case "cart":
              setCart(event.data);
              break;
            case "choices":
              current.choices = event.data;
              current.operation = event.operation;
              break;
            case "preview":
              quote = event.data;
              break;
            case "approval":
              if (quote)
                pending = {
                  reference: event.reference,
                  stage: event.stage,
                  quote,
                };
              break;
            case "order":
              current.trace.push(event.data.status);
              break;
            case "error":
              current.reply = event.message;
              pending = undefined;
              break;
          }
          setEntries((old) => [...old.slice(0, -1), { ...current }]);
        }
        setApproval(pending);
      } finally {
        await refresh(token);
      }
    }).then(() => box.current?.focus());
  }
  return (
    <>
      <header>
        <div className="brand">
          <span>✳</span> Twiggy Genie
        </div>
        <small>Simulated orders</small>
        {token && (
          <nav>
            <button disabled={busy} onClick={() => setEditing(!editing)}>
              {editing ? "Back to chat" : profile?.city + " · Profile"}
            </button>
            <button
              disabled={busy}
              onClick={() =>
                run(async () => {
                  try {
                    await request("auth/logout", token, {});
                  } finally {
                    location.reload();
                  }
                })
              }
            >
              Sign out
            </button>
          </nav>
        )}
      </header>
      {error && (
        <p role="alert">
          {error}
          {error === "Conversation unavailable." && (
            <button
              onClick={() => {
                conversation.current = undefined;
                setEntries([]);
                setError("");
              }}
            >
              Start new chat
            </button>
          )}
        </p>
      )}
      {!token || editing ? (
        <main className="welcome">
          <section>
            <div className="illustration" aria-hidden="true">
              <svg viewBox="0 0 320 210">
                <ellipse cx="160" cy="188" rx="110" ry="12" fill="#b6b694" />
                <path
                  d="M138 75Q110 49 145 18M177 75Q150 49 184 8"
                  fill="none"
                  stroke="#fff9df"
                  strokeWidth="9"
                  strokeLinecap="round"
                />
                <path d="M64 104Q98 28 170 98Q222 33 260 104" fill="#427042" />
                <circle cx="142" cy="91" r="39" fill="#fff9df" />
                <circle cx="142" cy="91" r="20" fill="#ffb541" />
                <path
                  d="M190 110L285 25M199 115L301 42"
                  stroke="#713822"
                  strokeWidth="6"
                />
                <path
                  d="M45 100H275Q259 190 160 190Q61 190 45 100"
                  fill="#e35d35"
                />
                <path d="M51 117H269" stroke="#ffcb85" strokeWidth="8" />
              </svg>
            </div>
            <h1>{editing ? "Your preferences" : "What’s cooking?"}</h1>
            <p>
              Find a meal that fits your taste, budget and allergies. Review
              every order before it’s placed.
            </p>
          </section>
          <form className="panel" onSubmit={account}>
            <h2>
              {editing
                ? "Edit profile"
                : signup
                  ? "Create account"
                  : "Welcome back"}
            </h2>
            {!editing && (
              <>
                <label>
                  Email
                  <input
                    name="email"
                    type="email"
                    autoComplete="email"
                    required
                  />
                </label>
                <label>
                  Password
                  <input
                    type="password"
                    name="password"
                    autoComplete={signup ? "new-password" : "current-password"}
                    minLength={signup ? 12 : 1}
                    placeholder={signup ? "12 characters minimum" : ""}
                    required
                  />
                </label>
              </>
            )}
            {(signup || editing) && <Preferences profile={profile} />}
            <button disabled={busy} className="primary">
              {editing ? "Save changes" : signup ? "Create account" : "Sign in"}
            </button>
            {!editing && (
              <button
                type="button"
                onClick={() => {
                  setSignup(!signup);
                  setError("");
                }}
              >
                {signup ? "Back to sign in" : "Create an account"}
              </button>
            )}
          </form>
        </main>
      ) : (
        <main className="desk">
          <section className="panel chat">
            <div className="row">
              <h2>Ask Genie</h2>
              <small>
                {profile?.diet} · ₹{profile?.budget} limit
              </small>
            </div>
            <div ref={log} className="log" aria-live="polite">
              {!entries.length && (
                <>
                  <h1>Hungry?</h1>
                  <p>
                    Tell me what you feel like eating, how much to spend and
                    when you need it. Keep private details in Profile.
                  </p>
                  <button
                    disabled={busy}
                    onClick={() =>
                      send("Show me spicy food under ₹300 within 30 minutes")
                    }
                  >
                    Spicy, under ₹300, within 30 min ↗
                  </button>
                </>
              )}
              {entries.map((entry, i) => (
                <article key={i}>
                  <p className="bubble">{entry.user}</p>
                  {entry.trace.map((line, j) => (
                    <code key={j}>{line}</code>
                  ))}
                  {entry.choices.map((d) => (
                    <div className="choice" key={d.id}>
                      <div>
                        <b>
                          {d.name} · ₹{d.price}
                        </b>
                        <br />
                        <small>
                          {d.restaurant} · {d.eta_minutes} min · spice{" "}
                          {d.spice_level}/5 · {d.id}
                        </small>
                      </div>
                      {i === entries.length - 1 && !approval && (
                        <button
                          disabled={busy}
                          onClick={() =>
                            send(
                              (entry.operation === "swap" ? "Swap " : "Add ") +
                                d.id,
                            )
                          }
                        >
                          {entry.operation === "swap" ? "Swap" : "Add"}
                        </button>
                      )}
                    </div>
                  ))}
                  <p>{entry.reply}</p>
                </article>
              ))}
              {busy && <p role="status">Working…</p>}
              {approval && (
                <section className="review">
                  <h2>
                    {approval.stage === "REVIEW"
                      ? "Review order"
                      : "Confirm high total again"}
                  </h2>
                  <Lines cart={approval.quote} />
                  <p>
                    {approval.quote.destination.address || "City centre"},{" "}
                    {approval.quote.destination.city} ·{" "}
                    {approval.quote.eta_minutes} min
                  </p>
                  <p>
                    Expires{" "}
                    {new Date(approval.quote.expires_at).toLocaleTimeString()}
                  </p>
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={() => send("Confirm", "approve")}
                  >
                    Confirm ₹{approval.quote.total}
                  </button>
                  <button disabled={busy} onClick={() => send("Edit", "edit")}>
                    Edit
                  </button>
                  <button disabled={busy} onClick={() => send("No", "decline")}>
                    Decline
                  </button>
                </section>
              )}
            </div>
            <form
              className="composer"
              onSubmit={(e) => {
                e.preventDefault();
                send(box.current!.value);
                box.current!.value = "";
              }}
            >
              <input
                ref={box}
                aria-label="Message Genie"
                placeholder="Ask for a dish or edit your cart…"
                required
                maxLength={800}
                disabled={busy}
              />
              <button className="primary" disabled={busy}>
                Send
              </button>
            </form>
          </section>
          <aside>
            <section className="panel">
              <h2>Your cart</h2>
              {cart?.items.length ? (
                <>
                  <Lines cart={cart} />
                  <p>Limit ₹{cart.limit}</p>
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={() => send("Preview")}
                  >
                    Preview
                  </button>
                </>
              ) : (
                <p>No dishes yet.</p>
              )}
              {cart?.restaurant_name && (
                <button disabled={busy} onClick={() => send("Clear cart")}>
                  Clear cart
                </button>
              )}
            </section>
            <section className="panel">
              <div className="row">
                <h2>Recent orders</h2>
                <button
                  disabled={busy}
                  onClick={() => run(() => refresh(token))}
                >
                  Refresh
                </button>
              </div>
              {!orders.length && <p>No orders yet.</p>}
              {orders.map((o) => (
                <article key={o.order_id}>
                  <hr />
                  <strong>
                    {o.restaurant_name} · ₹{o.total}
                  </strong>
                  <p>
                    {o.status.replaceAll("_", " ")} · ETA {o.eta_minutes} min
                  </p>
                  <small>
                    {o.items.map((i) => i.quantity + " × " + i.name).join(", ")}
                  </small>
                  <code>{o.order_id}</code>
                  <button
                    disabled={busy}
                    onClick={() => send("Track " + o.order_id)}
                  >
                    Track
                  </button>
                  {o.can_cancel && (
                    <button
                      disabled={busy}
                      onClick={() => {
                        if (confirm("Cancel this simulated order?"))
                          send("Cancel " + o.order_id);
                      }}
                    >
                      Cancel
                    </button>
                  )}
                </article>
              ))}
            </section>
          </aside>
        </main>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
