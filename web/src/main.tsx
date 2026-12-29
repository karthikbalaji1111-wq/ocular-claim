import React, { useEffect, useState } from "react";
import { InMemoryWebStorage, UserManager, WebStorageStateStore } from "oidc-client-ts";
import { createRoot } from "react-dom/client";
import "./styles.css";

type Decision = "SUPPORTED" | "MORE_EVIDENCE_REQUIRED" | "MANUAL_REVIEW";
type QueueRow = { id: string; external_id: string; item: string; job_status: string; assessment_status: Decision | null; disposition: Decision | null };
type Photo = { id: string; upload_id: string; submitted_view: string; width: number; height: number };
type Detection = { photo_id: string; damage_class: string; bbox: [number, number, number, number]; confidence: number; model_version: string };
type Evidence = {
  status: Decision; missing_views: string[]; reasons: { reason: string; photo_ids: string[]; message_ids: string[] }[];
  conversation: { item: string | null; damage: string | null; cause: string | null; message_ids: string[] };
  photos: { photo_id: string; view: string | null; usable: boolean; issues: string[]; features: Record<string, number> }[];
  detections: Detection[]; explanation: string | null; explanation_status: string;
  independent_review_flags: string[]; versions: Record<string, string>; rules_version: string;
  visual_findings: Record<string, { observation: string; missing_views: string[]; photo_ids: string[] }>;
};
type DispositionEntry = {
  id: string; revision: number; evidence_revision: number; assessment_available: boolean;
  decision: Decision; reason: string; actor: string; overrides: boolean; device_match_confirmed: boolean;
  delivery_status: string; delivery_attempts: number; delivery_job_id: string; delivery_error: string | null;
};
type Detail = {
  claim: { external_id: string; item: string; evidence_revision: number; messages: { id: string; role: string; text: string }[] };
  job: { status: string; attempts: number; last_error: string | null }; photos: Photo[];
  assessment: Evidence | null;
  assessment_history: { evidence_revision: number; finding: Evidence; created_at: string }[];
  dispositions: DispositionEntry[];
};
type Session = { mode: string; role: string; subject: string };

const decisions: Decision[] = ["SUPPORTED", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW"];
const labels: Record<string, string> = {
  SUPPORTED: "Supported", MORE_EVIDENCE_REQUIRED: "More evidence required", MANUAL_REVIEW: "Manual review",
  queued: "Queued", running: "Analyzing", succeeded: "Completed", failed: "Failed",
  LAPTOP: "Laptop",
};
const human = (value: string) => labels[value] ?? value.toLowerCase().replaceAll("_", " ");
const initialToken = import.meta.env.VITE_DEMO === "true" ? "demo-adjuster" : "";

async function api<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`/api/v1${path}`, { ...options, headers, cache: "no-store" });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function Status({ value }: { value: string }) {
  return <span className={`status status-${value.toLowerCase()}`}><i />{human(value)}</span>;
}

function PhotoCard({ photo, claimId, token, evidence }: { photo: Photo; claimId: string; token: string; evidence: Evidence | null }) {
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let url = "";
    setSource("");
    setError("");
    const path = `/claims/${claimId}/photos/${photo.id}`;
    async function load() {
      const grant = await api<{ token: string }>(`${path}/access`, token, { method: "POST", signal: controller.signal });
      const response = await fetch(`/api/v1${path}`, {
        headers: { Authorization: `Bearer ${token}`, "X-Photo-Grant": grant.token },
        signal: controller.signal, cache: "no-store",
      });
      if (!response.ok) throw new Error("Photo unavailable");
      const blob = await response.blob();
      const digest = response.headers.get("Content-Digest");
      if (digest) {
        const checksum = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
        const computed = btoa(String.fromCharCode(...new Uint8Array(checksum)));
        if (digest !== `sha-256=:${computed}:`) throw new Error("Photo integrity check failed");
      }
      if (!controller.signal.aborted) {
        url = URL.createObjectURL(blob);
        setSource(url);
      }
    }
    void load().catch((problem: Error) => {
      if (!controller.signal.aborted) setError(problem.message);
    });
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [claimId, photo.id, token, attempt]);

  const findings = evidence?.photos.find((item) => item.photo_id === photo.upload_id);
  const boxes = evidence?.detections.filter((box) => box.photo_id === photo.upload_id) ?? [];
  return <figure id={`photo-${photo.upload_id}`} className="photo">
    <div className="photo-stage" style={{ aspectRatio: photo.width / photo.height }}>
      {source ? <img src={source} alt={`Claim photo ${photo.upload_id}, ${human(photo.submitted_view)}`} /> :
        <div className="photo-placeholder">{error ? <div role="status">
          <p>{error}</p><button onClick={() => setAttempt(attempt + 1)}>Retry photo</button>
        </div> : "Loading photo…"}</div>}
      {source && boxes.map(({ bbox: [x1, y1, x2, y2], confidence, damage_class }, index) =>
        <div key={index} className="detection" style={{
          left: `${100 * x1 / photo.width}%`, top: `${100 * y1 / photo.height}%`,
          width: `${100 * (x2 - x1) / photo.width}%`, height: `${100 * (y2 - y1) / photo.height}%`,
        }}><span>{human(damage_class)} · {Math.round(100 * confidence)}%</span></div>)}
    </div>
    <figcaption><div><b>{human(photo.submitted_view)}</b><small>{photo.upload_id} · {photo.width} × {photo.height}</small></div>
      {findings && <span className={findings.usable ? "quality-good" : "quality-bad"}>{findings.usable ? "Usable" : "Needs attention"}</span>}
    </figcaption>
    {findings?.issues.map((item) => <small key={item} className="issue">{human(item)}</small>)}
  </figure>;
}

function ReviewForm({ claimId, detail, token, realMode, onSaved }: {
  claimId: string; detail: Detail; token: string; realMode: boolean; onSaved: () => void;
}) {
  const latest = detail.dispositions[0];
  const failedDelivery = detail.dispositions.find((entry) => entry.delivery_status === "failed");
  const pendingDelivery = detail.dispositions.find((entry) =>
    entry.delivery_status !== "failed" && entry.delivery_error === "INSURER_CONFIRMATION_PENDING");
  const [decision, setDecision] = useState<Decision | "">("");
  const [deviceConfirmed, setDeviceConfirmed] = useState(false);
  const needsDeviceConfirmation = realMode && decision === "SUPPORTED";
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [takeover, setTakeover] = useState(false);
  const awaitingAnalysis = !detail.assessment && ["queued", "running"].includes(detail.job.status);
  const [error, setError] = useState("");
  const [request, setRequest] = useState<{ body: string; key: string } | null>(null);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!decision) return;
    setBusy(true);
    setError("");
    const body = JSON.stringify({ decision, reason: reason.trim(), expected_revision: latest?.revision ?? 0,
      expected_evidence_revision: detail.claim.evidence_revision, human_only: awaitingAnalysis && takeover,
      device_match_confirmed: needsDeviceConfirmation && deviceConfirmed });
    const key = request?.body === body ? request.key : crypto.randomUUID();
    setRequest({ body, key });
    try {
      await api(`/claims/${claimId}/dispositions`, token, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": key }, body,
      });
      setReason("");
      setRequest(null);
      onSaved();
    } catch (problem) {
      setError((problem as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <section className="panel">
    <div className="section-head"><h2>Adjuster disposition</h2>{latest && <Status value={latest.decision} />}</div>
    {latest && <p className="muted">Revision {latest.revision} · Export {human(latest.delivery_status)} · {latest.actor}</p>}
    {failedDelivery && <p className="error" role="alert">
      Insurer export failed for review revision {failedDelivery.revision}. Give operations delivery job {failedDelivery.delivery_job_id}.
    </p>}
    {pendingDelivery && <p className="notice" role="status">
      Awaiting insurer confirmation for review revision {pendingDelivery.revision}. Delivery will retry automatically.
    </p>}
    {!detail.assessment && detail.job.status === "failed" && <p className="notice">Analysis is unavailable. Review the submitted evidence before recording a human decision.</p>}
    {detail.assessment || detail.job.status === "failed" || (awaitingAnalysis && takeover) ? <form onSubmit={submit}>
      {awaitingAnalysis && <p className="notice">Recording a human-only decision stops analysis of this evidence revision.</p>}
      <label>Decision<select aria-label="Decision" required value={decision} onChange={(event) => setDecision(event.target.value as Decision | "")}>
        <option value="" disabled>Select a decision</option>
        {decisions.map((value) => <option key={value} value={value}>{human(value)}</option>)}
      </select></label>
      {needsDeviceConfirmation && <label className="device-confirmation">
        <input type="checkbox" required checked={deviceConfirmed} onChange={(event) => setDeviceConfirmed(event.target.checked)} />
        I verified that the submitted photos show the device insured under this claim.
      </label>}
      <label>{detail.assessment && decision && decision !== detail.assessment.status ? "Override reason" : "Decision reason"}
        <textarea required maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)}
          placeholder="Record the evidence behind your decision." />
      </label>
      <button className="primary" type="submit" disabled={busy || !decision || !reason.trim() || (needsDeviceConfirmation && !deviceConfirmed)}>{busy ? "Saving…" : "Record disposition"}</button>
      {error && <p role="alert" className="error">{error}</p>}
      {awaitingAnalysis && <button type="button" className="text-button" onClick={() => setTakeover(false)}>Wait for analysis</button>}
    </form> : awaitingAnalysis ? <button className="text-button" onClick={() => setTakeover(true)}>Start human-only review</button> :
      <p className="muted">Review is unavailable.</p>}
    {detail.dispositions.length > 0 && <details><summary>Disposition history</summary>
      {detail.dispositions.map((entry) => <article key={entry.id} className="event">
        <b>Revision {entry.revision} · {human(entry.decision)}{entry.overrides ? " · Override" : ""}</b>
        <p>{entry.reason}</p><small>Evidence revision {entry.evidence_revision} · {entry.assessment_available ? "With machine assessment" : "Human-only review"} · {entry.actor} · Export {human(entry.delivery_status)} · {entry.delivery_attempts} attempts</small>
        {entry.delivery_error && <small>{human(entry.delivery_error)}</small>}
        {entry.device_match_confirmed && <small>Insured device confirmed by adjuster</small>}
      </article>)}
    </details>}
  </section>;
}

function ClaimView({ claimId, detail, token, realMode, onSaved }: {
  claimId: string; detail: Detail; token: string; realMode: boolean; onSaved: () => void;
}) {
  const evidence = detail.assessment;
  return <div className="claim-view">
    <header className="claim-header">
      <div><div className="eyebrow">Claim dossier</div><h1>{detail.claim.external_id}</h1><p>{human(detail.claim.item)} · Evidence revision {detail.claim.evidence_revision} · {detail.photos.length} submitted photos</p></div>
      <div className="claim-state"><Status value={evidence?.status ?? detail.job.status} />
        <small>Analysis {human(detail.job.status)} · {detail.job.attempts} attempts</small></div>
    </header>
    {detail.job.last_error && <p className="error" role="status">{human(detail.job.last_error)}</p>}
    <div className="detail-grid">
      <section className="panel photos-panel">
        <div className="section-head"><h2>Photo evidence</h2><span className="count">{detail.photos.length} photos</span></div>
        <div className="photo-grid">{detail.photos.map((photo) =>
          <PhotoCard key={photo.id} photo={photo} claimId={claimId} token={token} evidence={evidence} />,
        )}</div>
        {detail.photos.length === 0 && <p className="muted">No photos submitted.</p>}
      </section>
      <section className="panel summary">
        <div className="section-head"><h2>Evidence assessment</h2></div>
        {evidence ? <>
          <p>{evidence.explanation ?? "Generated explanation unavailable."}</p>
          {evidence.reasons.map((ref) => <div key={ref.reason} className="finding">
            <b>{human(ref.reason)}</b>
            <div className="references">
              {ref.photo_ids.map((id) => <a key={id} href={`#photo-${id}`}>Photo {id}</a>)}
              {ref.message_ids.map((id) => <a key={id} href={`#message-${id}`}>Message {id}</a>)}
            </div>
          </div>)}
          {evidence.missing_views.length > 0 && <div className="notice"><b>Missing views</b><ul>
            {evidence.missing_views.map((view) => <li key={view}>{human(view)}</li>)}
          </ul></div>}
          {evidence.independent_review_flags.length > 0 && <div className="notice">
            <b>History flags</b><ul>{evidence.independent_review_flags.map((flag) => <li key={flag}>{human(flag)}</li>)}</ul>
          </div>}
          <details><summary>Machine findings and versions</summary>
            <dl>
              {Object.entries(evidence.visual_findings).map(([damage, value]) =>
                <React.Fragment key={damage}><dt>{human(damage)}</dt><dd>{human(value.observation)}</dd></React.Fragment>)}
              {Object.entries(evidence.versions).map(([model, version]) =>
                <React.Fragment key={model}><dt>{model}</dt><dd>{version}</dd></React.Fragment>)}
              <dt>Rules</dt><dd>{evidence.rules_version}</dd>
            </dl>
          </details>
        </> : <p className="muted">Analysis {human(detail.job.status)}.</p>}
      </section>
      <section className="panel">
        <div className="section-head"><h2>Claim conversation</h2></div>
        {evidence && <dl className="reported">
          <dt>Reported item</dt><dd>{evidence.conversation.item ? human(evidence.conversation.item) : "Unclear"}</dd>
          <dt>Reported damage</dt><dd>{evidence.conversation.damage ? human(evidence.conversation.damage) : "Unclear"}</dd>
          <dt>Claimed cause</dt><dd>{evidence.conversation.cause ? human(evidence.conversation.cause) : "Unclear"}</dd>
        </dl>}
        {detail.claim.messages.map((message) => <article id={`message-${message.id}`} className="message" key={message.id}>
          <b>{human(message.role)}</b><small>{message.id}</small><p>{message.text}</p>
        </article>)}
      </section>
      {(detail.job.status === "succeeded" || detail.job.status === "failed") &&
        ((detail.dispositions.find((entry) => entry.evidence_revision === detail.claim.evidence_revision)?.decision ??
          evidence?.status) === "MORE_EVIDENCE_REQUIRED") &&
        <EvidenceForm key={`${claimId}:${detail.claim.evidence_revision}`} claimId={claimId}
          revision={detail.claim.evidence_revision} token={token} onSaved={onSaved} />}
      {detail.assessment_history.length > 0 && <section className="panel">
        <h2>Previous assessments</h2>
        {detail.assessment_history.map(({ evidence_revision, finding }) => <details key={evidence_revision}>
          <summary>Evidence revision {evidence_revision} · {human(finding.status)}</summary>
          <p>{finding.explanation ?? human(finding.reasons[0]?.reason ?? "Unavailable")}</p>
        </details>)}
      </section>}
      <ReviewForm key={`${claimId}:${detail.claim.evidence_revision}:${evidence?.status}:${detail.dispositions[0]?.revision}`} claimId={claimId} detail={detail} token={token} realMode={realMode} onSaved={onSaved} />
    </div>
  </div>;
}


type BrowserAuth = { mode: "demo" } | { mode: "real"; authority: string; client_id: string; scope: string };

function fileData(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Unable to read the selected photo."));
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
    reader.readAsDataURL(file);
  });
}

function EvidenceForm({ claimId, revision, token, onSaved }: {
  claimId: string; revision: number; token: string; onSaved: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [uploadId, setUploadId] = useState("");
  const [view, setView] = useState("screen_closeup");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || !uploadId) return;
    setError("");
    setBusy(true);
    try {
      if (!["image/png", "image/jpeg"].includes(file.type) || file.size > 4 * 1024 * 1024) {
        throw new Error("Choose a JPEG or PNG no larger than 4 MiB.");
      }
      const content_base64 = await fileData(file);
      await api(`/claims/${claimId}/evidence`, token, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": uploadId },
        body: JSON.stringify({ expected_evidence_revision: revision,
          photos: [{ id: uploadId, media_type: file.type, view, content_base64 }] }),
      });
      onSaved();
    } catch (problem) {
      setError((problem as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <section className="panel"><h2>Add requested evidence</h2>
    <form onSubmit={submit}>
      <label>Photo view<select value={view} onChange={(event) => {
        setView(event.target.value);
        setUploadId(crypto.randomUUID());
      }}><option value="screen_closeup">Screen close-up</option><option value="device_overview">Device overview</option>
        <option value="unknown">Other view</option></select></label>
      <label>Photo file<input required type="file" accept="image/jpeg,image/png" onChange={(event) => {
        setFile(event.target.files?.[0] ?? null);
        setUploadId(crypto.randomUUID());
      }} /></label>
      <button type="submit" className="primary" disabled={busy || !file}>{busy ? "Uploading…" : "Upload photo"}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  </section>;
}

function App() {
  const [oidc, setOidc] = useState<UserManager | null>(null);
  const [authMode, setAuthMode] = useState<"demo" | "real" | null>(null);
  const [token, setToken] = useState(initialToken);
  const [session, setSession] = useState<Session | null>(null);
  const [rows, setRows] = useState<QueueRow[]>([]);
  const [active, select] = useState("");
  const [loaded, setLoaded] = useState<{ id: string; data: Detail } | null>(null);
  const detail = loaded && loaded.id === active ? loaded.data : null;
  const [refresh, setRefresh] = useState(0);
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");
  const pageSize = 25;

  useEffect(() => {
    const controller = new AbortController();
    let manager: UserManager | undefined;
    function expired() {
      setToken("");
      setSession(null);
      setLoaded(null);
      setRows([]);
      setError("Your insurer session expired. Sign in again.");
      if (manager) void manager.removeUser().catch(() => {});
    }
    async function setup() {
      const response = await fetch("/api/v1/browser-auth", { signal: controller.signal, cache: "no-store" });
      if (!response.ok) throw new Error("Insurer sign-in is unavailable.");
      const config = await response.json() as BrowserAuth;
      if (controller.signal.aborted) return;
      setAuthMode(config.mode);
      if (config.mode === "demo") return;
      manager = new UserManager({
        authority: config.authority, client_id: config.client_id, scope: config.scope, response_type: "code",
        redirect_uri: `${location.origin}/oidc/callback`, post_logout_redirect_uri: location.origin,
        userStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
        stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
        automaticSilentRenew: false,
      });
      manager.events.addAccessTokenExpired(expired);
      setOidc(manager);
      if (location.pathname === "/oidc/callback") {
        try {
          const user = await manager.signinRedirectCallback();
          if (!controller.signal.aborted && !user.expired) setToken(user.access_token);
        } finally {
          history.replaceState(null, "", "/");
        }
      }
    }
    void setup().catch((problem: Error) => {
      if (!controller.signal.aborted) setError(problem.message);
    });
    return () => {
      controller.abort();
      manager?.events.removeAccessTokenExpired(expired);
    };
  }, []);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    api<Session>("/session", token, { signal: controller.signal }).then((identity) => {
      if (!controller.signal.aborted) {
        if (identity.role !== "adjuster") setError("Adjuster access is required.");
        else { setSession(identity); setError(""); }
      }
    }).catch((problem: Error) => { if (!controller.signal.aborted) setError(problem.message); });
    return () => controller.abort();
  }, [token]);

  useEffect(() => {
    if (!session) return;
    const controller = new AbortController();
    let busy = false;
    async function poll() {
      if (busy) return;
      busy = true;
      try {
        const queue = await api<QueueRow[]>(`/claims?limit=${pageSize + 1}&offset=${page * pageSize}`, token, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setRows(queue);
          setError("");
          select((current) => current || queue[0]?.id || "");
        }
      } catch (problem) {
        if (!controller.signal.aborted) setError((problem as Error).message);
      } finally { busy = false; }
    }
    void poll();
    const interval = window.setInterval(() => void poll(), 4000);
    return () => { controller.abort(); window.clearInterval(interval); };
  }, [token, session, refresh, page]);

  useEffect(() => {
    if (!active || !session) return;
    const controller = new AbortController();
    let busy = false;
    async function poll() {
      if (busy) return;
      busy = true;
      try {
        const value = await api<Detail>(`/claims/${active}`, token, { signal: controller.signal });
        if (!controller.signal.aborted) setLoaded({ id: active, data: value });
      } catch (problem) {
        if (!controller.signal.aborted) setError((problem as Error).message);
      } finally { busy = false; }
    }
    void poll();
    const interval = window.setInterval(() => void poll(), 3500);
    return () => { controller.abort(); window.clearInterval(interval); };
  }, [active, token, session, refresh]);

  function signOut() {
    setToken("");
    setSession(null);
    setRows([]);
    setLoaded(null);
    select("");
    setError("");
    setPage(0);
    if (oidc) void oidc.signoutRedirect().catch(() => {
      void oidc.removeUser().catch(() => {});
      setError("Signed out of this workspace. The insurer session may still be active.");
    });
  }

  return <>
    <header className="topbar">
      <div className="brand"><span className="brand-icon" aria-hidden="true">□</span><span>Evidence Review</span></div>
      {session && <div className="profile">{session.mode === "demo" && <span className="demo">Synthetic demo</span>}
        <span className="user">{session.subject}</span><button className="text-button" onClick={signOut}>Sign out</button></div>}
    </header>
    {!session ? <main className="signin panel"><h1>Adjuster workspace</h1>
      <button className="primary" disabled={!oidc && authMode !== "demo"} onClick={() => {
        setError("");
        if (authMode === "demo") setToken(initialToken);
        else if (oidc) void oidc.signinRedirect().catch((problem: Error) => setError(problem.message));
      }}>{authMode === "demo" ? "Open synthetic workspace" : "Sign in with your insurer"}</button>
      {error && <p role="alert" className="error">{error}</p>}
    </main> : <div className="workspace">
      <aside className="queue"><div className="queue-head"><div><span className="eyebrow">Workspace</span><h2>Claim queue</h2></div>
        <button className="text-button" onClick={() => setRefresh((value) => value + 1)}>Refresh</button></div>
        <nav aria-label="Claim queue">{rows.slice(0, pageSize).map((row) =>
          <button className={row.id === active ? "claim-row active" : "claim-row"} key={row.id} onClick={() => select(row.id)}
            aria-current={row.id === active ? "true" : undefined}>
            <b>{row.external_id}</b><span>{human(row.item)}</span><Status value={row.disposition ?? row.assessment_status ?? row.job_status} />
          </button>,
        )}</nav>
        <div className="queue-pages">
          <button className="text-button" disabled={!page} onClick={() => { select(""); setPage(page - 1); }}>Previous</button>
          <button className="text-button" disabled={rows.length <= pageSize} onClick={() => { select(""); setPage(page + 1); }}>Next</button>
        </div>
      </aside>
      <main className="main-content">
        {error && <p role="alert" className="error">{error}</p>}
        {active && detail ? <ClaimView claimId={active} detail={detail} token={token} realMode={session.mode === "real"} onSaved={() => setRefresh((value) => value + 1)} /> :
          <div className="empty panel"><h1>{active ? "Opening claim…" : "No claims in the queue"}</h1>
            {!active && session.mode === "demo" && <p>Load the synthetic sample claims to start a review.</p>}</div>}
      </main>
    </div>}
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
