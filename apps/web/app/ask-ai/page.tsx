"use client";

/**
 * AI Video: describe a video (or attach a PowerPoint, pictures, a recording) in
 * the chat on the left, refine the storyboard on the right, generate. The result
 * opens in the ordinary video editor.
 *
 * The open video is in the URL (?p=<project>), so a reload, the header's activity
 * link and the editor's "Edit with AI" all land back on it. A project is created
 * only once there is something to put in it.
 */

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { listReusableRecordings, listVoices, mediaUrl, pokeActivity, type ReusableRecording, type Voice } from "@/lib/api";
import {
  attachFile,
  attachRecording,
  cancelStudio,
  createStudio,
  generateStudio,
  getStudio,
  giveLogin,
  isBusy,
  listStudios,
  money,
  savePlan,
  sendMessage,
  skipLogin,
  type Studio,
  type StudioPlan,
  type StudioSummary,
} from "@/lib/studio";
import { IconPlus, IconSparkles, IconUpload, IconVideo } from "@/components/icons";
import { ProgressBar } from "@/components/ProgressBar";
import { SceneCard, THEMES } from "@/components/studio/SceneCard";
import { Spinner } from "@/components/ui";

const IDEAS = [
  "A 2-minute sales video for our product: the problem, how it works, the benefits, and a call to action.",
  "A short onboarding video that explains our process to new team members.",
  "Turn my presentation into a narrated explainer for customers.",
];
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** What this video has cost in AI so far; opens to show each call. */
function UsageLine({ studio }: { studio: Studio }) {
  const { usage, usage_total: t, ai_calls } = studio;
  if (!usage.length)
    return ai_calls ? <p className="text-xs text-[var(--text-3)]">AI cost was not tracked when this was made</p> : null;
  const n = (x: number) => x.toLocaleString();
  return (
    <details className="text-xs text-[var(--text-2)]">
      <summary className="w-fit cursor-pointer select-none hover:text-[var(--text)]">
        AI cost: {t.cost === null ? "unknown" : money(t.cost)} · {n(t.input + t.output)} tokens · {t.calls} call{t.calls === 1 ? "" : "s"}
      </summary>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[460px] text-left">
          <thead className="text-[var(--text-3)]">
            <tr>
              {["When", "For", "Model", "Input", "Output", "Cost"].map((h, i) => (
                <th key={h} className={`pb-1 pr-4 font-medium ${i > 2 ? "text-right" : ""}`}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {usage.map((u, i) => (
              <tr key={i} className="border-t border-[var(--border)]">
                <td className="py-1 pr-4">{new Date(u.at).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}</td>
                <td className="py-1 pr-4">{u.kind === "storyboard" ? "Storyboard" : "Change"}</td>
                <td className="py-1 pr-4">{u.model.split("/").pop()}</td>
                <td className="py-1 pr-4 text-right tabular-nums">{n(u.input)}</td>
                <td className="py-1 pr-4 text-right tabular-nums">{n(u.output)}</td>
                <td className="py-1 text-right tabular-nums">{u.cost === null ? "unknown" : money(u.cost)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1.5 text-[var(--text-3)]">Tokens and cost as reported by the AI provider. Generating and exporting are free.</p>
    </details>
  );
}

/** Asks for the sign-in a linked site needs. What is typed lives only in this
 *  card until it is sent, and is cleared either way. */
function SignInCard({
  login,
  disabled,
  onSignIn,
  onSkip,
  onCancel,
}: {
  login: NonNullable<Studio["login"]>;
  disabled: boolean;
  onSignIn: (username: string, password: string) => void;
  onSkip: () => void;
  onCancel: () => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  return (
    <form
      className="space-y-2.5 rounded-xl border border-[var(--brand)] bg-[var(--card)] p-3.5"
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault();
        if (!username.trim() || !password) return;
        onSignIn(username.trim(), password);
        setPassword("");
      }}
    >
      <p className="break-words text-[13.5px] font-semibold">Sign in to {login.host}</p>
      <input className="input" aria-label="Username or email" placeholder="Username or email" autoComplete="off" maxLength={200} value={username} disabled={disabled} onChange={(e) => setUsername(e.target.value)} />
      <input className="input" type="password" aria-label="Password" placeholder="Password" autoComplete="new-password" maxLength={200} value={password} disabled={disabled} onChange={(e) => setPassword(e.target.value)} />
      <p className="text-xs leading-relaxed text-[var(--text-2)]">
        Used once to open this site, then discarded: your password is not saved or sent to the AI. Text on the screens I record is sent to
        the AI to write the narration, so use a demo account if you can.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn btn-primary btn-sm" disabled={disabled || !username.trim() || !password}>
          {disabled && <Spinner className="h-3 w-3" />} Sign in and record
        </button>
        <button type="button" className="btn btn-secondary btn-sm" disabled={disabled} onClick={onSkip}>
          Continue without
        </button>
        <button type="button" className="btn btn-ghost btn-sm" disabled={disabled} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function AiVideo() {
  const router = useRouter();
  const pid = useSearchParams().get("p");
  const [studio, setStudio] = useState<Studio | null>(null);
  const [recent, setRecent] = useState<StudioSummary[]>([]);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [recordings, setRecordings] = useState<ReusableRecording[]>([]);
  const [draft, setDraft] = useState<StudioPlan | null>(null); // hand edits not saved yet
  const [text, setText] = useState("");
  const [minutes, setMinutes] = useState(2);
  const [pending, setPending] = useState<string | null>(null); // what we're waiting for
  const [asked, setAsked] = useState<string | null>(null); // shown in the chat while the AI thinks
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const current = useRef<string | null>(pid); // ignore answers for a video no longer open

  const accept = useCallback((s: Studio) => {
    if (current.current && current.current !== s.project_id) return;
    setStudio(s);
  }, []);

  useEffect(() => {
    current.current = pid;
    setDraft(null);
    setError(null);
    listStudios().then(setRecent).catch(() => setRecent([]));
    if (!pid) {
      setStudio(null);
      return;
    }
    if (studio?.project_id !== pid) {
      setStudio(null);
      getStudio(pid).then(accept).catch((e) => setError(errText(e)));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid]);

  useEffect(() => {
    listVoices().then((v) => setVoices(v.voices)).catch(() => setVoices([]));
    listReusableRecordings().then(setRecordings).catch(() => setRecordings([]));
  }, []);

  const busy = isBusy(studio);
  useEffect(() => {
    if (!busy || !pid) return;
    const t = setInterval(() => getStudio(pid).then(accept).catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [busy, pid, accept]);

  useEffect(() => {
    // braces matter: newer Chrome returns a Promise here, which React would call as a cleanup
    void endRef.current?.scrollIntoView({ block: "nearest" });
  }, [studio?.messages.length, asked]);

  /** Run one action with a spinner; hand edits are saved first so nothing is lost. */
  const run = async (label: string, action: (id: string) => Promise<Studio>): Promise<boolean> => {
    if (pending) return false;
    setPending(label);
    setError(null);
    try {
      let id = studio?.project_id;
      if (!id) {
        const made = await createStudio();
        id = made.project_id;
        current.current = id;
        setStudio(made);
        router.replace(`/ask-ai?p=${id}`);
      }
      if (draft) {
        accept(await savePlan(id, draft));
        setDraft(null);
      }
      accept(await action(id));
      return true;
    } catch (e) {
      setError(errText(e));
      return false;
    } finally {
      setPending(null);
    }
  };

  const send = async () => {
    const t = text.trim();
    if (!t || pending || busy) return;
    setAsked(t);
    setText("");
    const ok = await run("ai", (id) => sendMessage(id, t, minutes));
    setAsked(null);
    if (!ok) setText(t); // don't make them type it again
  };

  const attach = async (files: FileList | null) => {
    for (const f of Array.from(files ?? [])) {
      if (!(await run("file", (id) => attachFile(id, f)))) break;
    }
    if (fileRef.current) fileRef.current.value = "";
  };

  const plan = draft ?? studio?.plan ?? null;
  const edit = (p: Partial<StudioPlan>) => plan && setDraft({ ...plan, ...p });
  const locked = busy || pending !== null;
  // Colour references the user gave, offered next to the built-in looks.
  const refs = (studio?.media ?? []).filter((m, i, all) => m.palette && !all.slice(i + 1).some((x) => x.key === m.key));
  const looks = [
    ...refs.map((m) => ({ id: `ref:${m.id}`, name: `Match ${m.label}`, colors: [m.palette!.ink, m.palette!.acc, m.palette!.cta] })),
    ...THEMES,
  ];
  const lookId =
    plan?.theme !== "custom" ? plan?.theme : (looks.find((l) => refs.some((m) => `ref:${m.id}` === l.id && m.palette!.acc === plan.palette?.acc && m.palette!.ink === plan.palette?.ink))?.id ?? "custom");
  const pickLook = (id: string): Partial<StudioPlan> => {
    const ref = refs.find((m) => `ref:${m.id}` === id);
    return ref ? { theme: "custom", palette: ref.palette!, theme_chosen: true } : { theme: id, theme_chosen: true };
  };
  const needsLook = plan?.theme_chosen === false;
  const waitingAi = pending === "ai";
  // One recording per project: the API attaches a project's latest.
  const sources = recordings.filter((r, i, all) => r.project_id !== pid && all.findIndex((x) => x.project_id === r.project_id) === i);

  return (
    <main className="mx-auto flex max-w-[1600px] flex-col gap-5 px-5 py-5 lg:h-[calc(100dvh-112px)] lg:flex-row">
      {/* ---- chat ---- */}
      <section className="card flex min-h-[480px] flex-col overflow-hidden lg:w-[400px] lg:flex-none">
        <header className="flex items-center gap-2 border-b border-[var(--border)] px-4 py-3">
          <IconSparkles width={18} height={18} className="flex-none text-[var(--brand)]" />
          <h1 className="min-w-0 flex-1 truncate text-[15px] font-semibold">{studio?.name ?? "AI Video"}</h1>
          {pid && (
            <Link href="/ask-ai" className="btn btn-ghost btn-sm">
              <IconPlus width={14} height={14} /> New
            </Link>
          )}
        </header>

        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4" aria-live="polite">
          {!studio?.messages.length && !asked && (
            <>
              <p className="text-[13.5px] leading-relaxed text-[var(--text-2)]">
                Tell me what the video should say and who it is for, attach a PowerPoint, or paste a link and I&apos;ll
                record that page. You get a storyboard you can change before anything is made.
              </p>
              {IDEAS.map((i) => (
                <button
                  key={i}
                  onClick={() => setText(i)}
                  className="block w-full rounded-lg border border-[var(--border)] px-3 py-2 text-left text-[13px] text-[var(--text)] hover:border-[var(--brand)] hover:bg-[var(--brand-soft)]"
                >
                  {i}
                </button>
              ))}
              {!pid && recent.length > 0 && (
                <div className="pt-3">
                  <p className="eyebrow">Your AI videos</p>
                  <ul className="mt-2 space-y-1">
                    {recent.slice(0, 8).map((r) => (
                      <li key={r.project_id}>
                        <Link href={`/ask-ai?p=${r.project_id}`} className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-[13px] hover:bg-[var(--hover)]">
                          <IconVideo width={14} height={14} className="flex-none text-[var(--text-3)]" />
                          <span className="truncate">{r.name}</span>
                          <span className="ml-auto flex-none text-xs text-[var(--text-3)]">
                            {r.scenes} scenes{r.cost !== null && ` · ${money(r.cost)}`}
                          </span>
                        </Link>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
          {[...(studio?.messages ?? []), ...(asked ? [{ role: "user" as const, text: asked }] : [])].map((m, i) => (
            <div key={i} className={m.role === "user" ? "flex justify-end" : ""}>
              <p
                className={`max-w-[88%] whitespace-pre-wrap break-words rounded-xl px-3.5 py-2 text-[13.5px] leading-relaxed ${
                  m.role === "user" ? "bg-[var(--navy)] text-white" : "bg-[var(--hover)] text-[var(--text)]"
                }`}
              >
                {m.text}
              </p>
            </div>
          ))}
          {waitingAi && (
            <p className="flex items-center gap-2 text-[13px] text-[var(--text-2)]">
              <Spinner className="text-[var(--brand)]" /> {plan ? "Updating the storyboard…" : "Writing the storyboard…"}
            </p>
          )}
          {studio?.login && !asked && (
            <SignInCard
              key={studio.project_id}
              login={studio.login}
              disabled={pending !== null}
              onSignIn={(u, p) => void run("login", (id) => giveLogin(id, u, p))}
              onSkip={() => void run("login", skipLogin)}
              onCancel={() => void run("cancel", cancelStudio)}
            />
          )}
          {busy && !plan && (
            <div className="flex items-center gap-2 text-[13px] text-[var(--text-2)]">
              <Spinner className="text-[var(--brand)]" />
              <span className="min-w-0 flex-1 break-words">{studio?.message ?? "Working…"}</span>
              <button className="btn btn-ghost btn-sm" disabled={studio?.status === "cancelling"} onClick={() => void run("cancel", cancelStudio)}>
                Cancel
              </button>
            </div>
          )}
          {error && (
            <p role="alert" className="rounded-lg border border-[#D9534F]/30 bg-[#D9534F]/10 px-3 py-2 text-[13px] text-[var(--error)]">
              {error}
            </p>
          )}
          <div ref={endRef} />
        </div>

        <footer className="space-y-2 border-t border-[var(--border)] p-3">
          {(studio?.media ?? []).some((m) => m.kind !== "clip" && m.key) && (
            <div className="flex gap-2 overflow-x-auto" aria-label="Attached pictures">
              {(studio?.media ?? [])
                .filter((m, i, all) => m.kind !== "clip" && m.key && all.findIndex((x) => x.key === m.key) === i)
                .map((m) => (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img key={m.id} src={mediaUrl(m.key!)} alt={m.label} title={m.label} className="h-12 w-20 flex-none rounded-md border border-[var(--border)] object-cover" />
                ))}
            </div>
          )}
          <textarea
            className="input resize-none"
            rows={3}
            aria-label="Message"
            onPaste={(e) => {
              // a screenshot on the clipboard becomes an attachment
              if (e.clipboardData.files.length && !locked) {
                e.preventDefault();
                void attach(e.clipboardData.files);
              }
            }}
            placeholder={plan ? "Ask for a change, like “make the opening shorter”" : "Describe your video…"}
            value={text}
            maxLength={12000}
            disabled={busy}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void send();
              }
            }}
          />
          <div className="flex items-center gap-2">
            <input ref={fileRef} type="file" hidden multiple accept=".pptx,image/png,image/jpeg,image/webp" onChange={(e) => void attach(e.target.files)} />
            <button className="btn btn-secondary btn-sm" disabled={locked} onClick={() => fileRef.current?.click()} title="PowerPoint (.pptx) or pictures">
              {pending === "file" ? <Spinner className="h-3 w-3" /> : <IconUpload width={14} height={14} />} Attach
            </button>
            {!plan && (
              <select className={"input w-auto py-1.5 text-xs"} aria-label="Video length" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
                {[1, 2, 3, 5].map((m) => (
                  <option key={m} value={m}>
                    {m} min
                  </option>
                ))}
              </select>
            )}
            <button className="btn btn-primary btn-sm ml-auto" disabled={!text.trim() || locked} onClick={() => void send()}>
              Send
            </button>
          </div>
          {sources.length > 0 && (
            <select
              className="input py-1.5 text-xs"
              aria-label="Show screens from a recording"
              value=""
              disabled={locked}
              onChange={(e) => e.target.value && void run("recording", (id) => attachRecording(id, e.target.value))}
            >
              <option value="">Show screens from a recording…</option>
              {sources.map((r) => (
                <option key={r.project_id} value={r.project_id}>
                  {r.project_name}
                </option>
              ))}
            </select>
          )}
        </footer>
      </section>

      {/* ---- storyboard ---- */}
      <section className="flex min-w-0 flex-1 flex-col">
        {!plan ? (
          <div className="card flex flex-1 flex-col items-center justify-center px-6 py-16 text-center">
            {pid && !studio && !error ? (
              <Spinner className="text-[var(--brand)]" />
            ) : (
              <>
                <IconVideo width={34} height={34} className="text-[var(--text-3)]" />
                <p className="mt-3 text-sm font-medium">Your storyboard will appear here</p>
                <p className="mt-1 max-w-sm text-sm text-[var(--text-2)]">
                  {studio?.slides ? `${studio.slides} slides are ready. Send a message to begin.` : "Describe a video or attach a PowerPoint to begin."}
                </p>
              </>
            )}
          </div>
        ) : (
          <>
            <div className="card mb-4 p-4">
              <div className="flex flex-wrap items-center gap-2.5">
                <div className="mr-auto">
                  <p className="text-[15px] font-semibold">Storyboard</p>
                  <p className="text-xs text-[var(--text-2)]">
                    {plan.scenes.length} scenes · about {mmss(studio?.seconds ?? 0)}
                    {draft ? " · unsaved changes" : ""}
                  </p>
                </div>
                <select className="input w-auto" aria-label="Design" value={plan.design ?? "glass"} disabled={locked} onChange={(e) => edit({ design: e.target.value })}>
                  <option value="glass">Glass design</option>
                  <option value="editorial">Editorial design</option>
                  <option value="bold">Bold design</option>
                </select>
                <select
                  className="input w-auto"
                  aria-label="Look"
                  value={needsLook ? "" : lookId}
                  disabled={locked}
                  onChange={(e) => e.target.value && edit(pickLook(e.target.value))}
                >
                  {needsLook && <option value="">Choose a look…</option>}
                  {lookId === "custom" && <option value="custom">Custom colours</option>}
                  {looks.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
                <select className="input w-auto" aria-label="Voice" value={plan.voice_id} disabled={locked} onChange={(e) => edit({ voice_id: e.target.value })}>
                  {voices.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.name} ({v.accent})
                    </option>
                  ))}
                </select>
                <label className="flex items-center gap-1.5 text-[13px]">
                  <input type="checkbox" className="accent-[#1E8F8E]" checked={plan.music} disabled={locked} onChange={(e) => edit({ music: e.target.checked })} />
                  Music
                </label>
                {draft && (
                  <button className="btn btn-secondary" disabled={locked} onClick={() => void run("save", getStudio)}>
                    Save
                  </button>
                )}
                {studio?.has_video && (
                  <Link href={`/projects/${studio.project_id}/video`} className={`btn ${studio.outdated || draft ? "btn-secondary" : "btn-primary"}`}>
                    Open in editor
                  </Link>
                )}
                {busy ? (
                  <button className="btn btn-secondary" disabled={studio?.status === "cancelling"} onClick={() => void run("cancel", cancelStudio)}>
                    {studio?.status === "cancelling" ? "Stopping…" : "Cancel"}
                  </button>
                ) : (
                  <button
                    className={`btn ${!studio?.has_video || studio.outdated || draft ? "btn-primary" : "btn-secondary"}`}
                    disabled={locked || needsLook}
                    title={needsLook ? "Choose a look first" : undefined}
                    onClick={() => void run("generate", generateStudio).then((ok) => ok && pokeActivity())}
                  >
                    {pending === "generate" && <Spinner className="h-3.5 w-3.5" />}
                    {studio?.has_video ? "Regenerate" : "Generate video"}
                  </button>
                )}
              </div>
              {needsLook && (
                <div className="mt-3 rounded-xl border border-[var(--brand)] p-3">
                  <p className="text-[13.5px] font-semibold">Which look should this video have?</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {looks.map((l) => (
                      <button key={l.id} className="btn btn-secondary btn-sm" disabled={locked} onClick={() => edit(pickLook(l.id))}>
                        <span className="flex" aria-hidden>
                          {l.colors.map((c) => (
                            <span key={c} className="h-3.5 w-3.5 border border-[var(--border)]" style={{ background: c }} />
                          ))}
                        </span>
                        {l.name}
                      </button>
                    ))}
                    <button className="btn btn-ghost btn-sm" disabled={locked} onClick={() => fileRef.current?.click()}>
                      <IconUpload width={14} height={14} /> Use a picture&apos;s colours
                    </button>
                  </div>
                  <p className="mt-2 text-xs text-[var(--text-2)]">Or paste a YouTube link in the chat to use its colours.</p>
                </div>
              )}
              {studio && (
                <div className="mt-2">
                  <UsageLine studio={studio} />
                </div>
              )}
              {busy && (
                <div className="mt-3">
                  <p className="mb-1.5 text-[13px] text-[var(--text-2)]">{studio?.message ?? "Working…"}</p>
                  <ProgressBar value={studio?.status === "queued" ? null : studio?.progress} />
                </div>
              )}
              {studio?.status === "error" && (
                <p role="alert" className="mt-3 text-[13px] text-[var(--error)]">
                  {studio.error ?? "The video could not be generated."}
                </p>
              )}
              {studio?.has_video && !busy && (studio.outdated || draft) && (
                <p className="mt-3 text-[13px] text-[var(--text-2)]">The storyboard has changed. Regenerate to update the video; only changed scenes are redrawn.</p>
              )}
            </div>
            <ol className="grid min-h-0 flex-1 auto-rows-max grid-cols-1 content-start gap-4 overflow-y-auto pb-4 pr-1 md:grid-cols-2 2xl:grid-cols-3">
              {plan.scenes.map((s, i) => (
                <SceneCard
                  key={s.id}
                  scene={s}
                  index={i}
                  count={plan.scenes.length}
                  plan={plan}
                  media={studio?.media ?? []}
                  onUpload={() => fileRef.current?.click()}
                  disabled={locked}
                  onChange={(next) => edit({ scenes: plan.scenes.map((x, j) => (j === i ? next : x)) })}
                  onMove={(by) => {
                    const scenes = [...plan.scenes];
                    const [moved] = scenes.splice(i, 1);
                    scenes.splice(i + by, 0, moved);
                    edit({ scenes });
                  }}
                  onDelete={() => edit({ scenes: plan.scenes.filter((_, j) => j !== i) })}
                />
              ))}
            </ol>
          </>
        )}
      </section>
    </main>
  );
}

/** useSearchParams needs a Suspense boundary. */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <AiVideo />
    </Suspense>
  );
}
