import { AGENT_ROLES, parseToolCommand } from "./components/composerUtils";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "./api";
import { newRun, wasStopped, type Run } from "./runs";
import { AuthGate, Session } from "./components/AuthGate";
import { Composer } from "./components/Composer";
import { ReauthDialog } from "./components/ReauthDialog";
import { ThreadView } from "./components/ThreadView";
import { ChatThread, type ChatMessage } from "./components/ChatThread";
import { AgentFeed } from "./components/AgentFeed";
import { CopilotStream } from "./components/CopilotStream";
import { RefreshIcon, SettingsIcon, SparkleIcon } from "./components/Icons";
import { Sidebar } from "./components/Sidebar";
import { TopBarDrawers } from "./components/TopBarDrawers";
import { AgentsPage } from "./pages/AgentsPage";
import { ConsoleProps } from "./pages/context";
import { GovernancePage } from "./pages/GovernancePage";
import { InsurancePage } from "./pages/InsurancePage";
import { OverviewPage } from "./pages/OverviewPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { FeedbackPage } from "./pages/FeedbackPage";
import { InboxPage } from "./pages/InboxPage";
import { NotificationBell } from "./components/NotificationBell";
import { StudioPage } from "./pages/StudioPage";
import { SecurityPage } from "./pages/SecurityPage";
import { TasksPage } from "./pages/TasksPage";
import { TeamPage } from "./pages/TeamPage";
import { UsagePage } from "./pages/UsagePage";
import { capabilities, consoleFor, View, viewsFor } from "./rbac";
import {
  ActiveDrawer,
  ClarificationQuestion,
  ContextReconstruction,
  Project,
  ProjectSnapshot,
  RequirementFinding,
  RequirementVersion,
  RoutingDecision,
  Task,
  ToolOperation,
} from "./types";

/** Console URLs: /p/<project_id>/<view>, and /p/<project_id>/workspace/t/<task_id> when a task's own thread is open
 *  beside the workspace thread. The server's dashboard_route uses the same /p/<project_id>/ prefix. */
function readLocation(path = window.location.pathname): { projectId: string; view: View | null; taskId: string | null } {
  const match = path.match(/^\/p\/([^/]+)(?:\/([a-z]+))?(?:\/t\/([^/]+))?/);
  return { projectId: match?.[1] ?? "", view: (match?.[2] as View | undefined) ?? null, taskId: match?.[3] ?? null };
}

type Theme = "light" | "dark";

function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() =>
    (window.localStorage?.getItem("st-theme") as Theme | null) ?? "light");
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage?.setItem("st-theme", theme);
  }, [theme]);
  return [theme, () => setTheme((current) => (current === "light" ? "dark" : "light"))];
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [sessionChecked, setSessionChecked] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api<Session>("/api/v1/me")
      .then((me) => { if (!cancelled) setSession(me); })
      .catch(() => { if (!cancelled) setSession(null); })
      .finally(() => { if (!cancelled) setSessionChecked(true); });
    const expired = () => setSession(null);
    window.addEventListener("st:unauthorized", expired);
    return () => { cancelled = true; window.removeEventListener("st:unauthorized", expired); };
  }, []);

  if (!sessionChecked) return null;
  if (!session) return <AuthGate onAuthenticated={setSession} />;
  return <Workspace session={session} onSessionChange={setSession} />;
}

function Workspace({ session, onSessionChange }: { session: Session; onSessionChange: (s: Session | null) => void }) {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [drawer, setDrawer] = useState<ActiveDrawer>("none");
  const [requestedView, setRequestedView] = useState<View | null>(() => readLocation().view);
  const [theme, toggleTheme] = useTheme();

  const [projects, setProjects] = useState<Project[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string>(() => readLocation().projectId);
  // The task whose own thread is open beside the workspace thread (the workspace thread itself never closes).
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(() => readLocation().taskId);

  const [versions, setVersions] = useState<RequirementVersion[]>([]);
  const [findings, setFindings] = useState<RequirementFinding[]>([]);
  const [questions, setQuestions] = useState<ClarificationQuestion[]>([]);
  const [snapshots, setSnapshots] = useState<ProjectSnapshot[]>([]);
  const [reconstruction, setReconstruction] = useState<ContextReconstruction | null>(null);
  const [toolOperations, setToolOperations] = useState<ToolOperation[]>([]);

  const [routingPolicy, setRoutingPolicy] = useState<"fixed" | "cost_transfer">("fixed");
  const [executionClass, setExecutionClass] = useState<"CENTRAL" | "LOCAL">("CENTRAL");
  const [routingDecision, setRoutingDecision] = useState<RoutingDecision | null>(null);

  const [promptText, setPromptText] = useState("");
  const [attachments, setAttachments] = useState<File[]>([]);
  const [submitting, setSubmitting] = useState(false);
  // The task thread has its own composer, so typing in one thread never sends to the other.
  const [childText, setChildText] = useState("");
  const [childAttachments, setChildAttachments] = useState<File[]>([]);
  const [childSubmitting, setChildSubmitting] = useState(false);
  const [childPending, setChildPending] = useState<string | null>(null);
  const [childPoke, setChildPoke] = useState(0);
  const [showActivity, setShowActivity] = useState(false);
  // Which task is being analysed right now (the indicator belongs to that task's thread only), and the last
  // analysis failure per task.
  const [analyzingTaskId, setAnalyzingTaskId] = useState<string | null>(null);
  const [analysisErrors, setAnalysisErrors] = useState<Record<string, string>>({});
  const [pageRefresh, setPageRefresh] = useState(0);
  const [chatLog, setChatLog] = useState<ChatMessage[]>([]);
  const [threadPoke, setThreadPoke] = useState(0);
  const [pendingText, setPendingText] = useState<string | null>(null);
  const chatWaiting = false; // chat replies now arrive through the stored thread (ThreadView)
  const runRef = useRef<Run | null>(null);
  const [feedPoke, setFeedPoke] = useState(0);
  const [showToolRunner, setShowToolRunner] = useState(false);
  const [banner, setBanner] = useState<{ text: string; isError: boolean } | null>(null);

  const notify = useCallback((text: string, isError = false) => {
    setBanner({ text, isError });
  }, []);

  // A signed-in user opening the "confirm your new email" link (the signed-out case is handled by AuthGate).
  useEffect(() => {
    const token = new URLSearchParams(window.location.search).get("confirm-email");
    if (!token || !session) return;
    window.history.replaceState(null, "", window.location.pathname);
    api<{ email: string }>("/api/v1/auth/email-change/confirm", { method: "POST", body: JSON.stringify({ token }) })
      .then((r) => notify(`Your email is now ${r.email}.`))
      .catch((err) => notify(err instanceof Error ? err.message : "This confirmation link is not valid", true));
  }, [session, notify]);

  const refreshAll = useCallback(async () => {
    try {
      const [projectList, taskList] = await Promise.all([
        api<Project[]>("/api/projects"),
        api<Task[]>("/api/tasks"),
      ]);
      onSessionChange(await api<Session>("/api/v1/me"));
      const uniqueProjects = projectList.filter(
        (project, index, self) =>
          index === self.findIndex((p) => p.project_id === project.project_id),
      );
      setProjects(uniqueProjects);
      setTasks(taskList);
      setSelectedProjectId((current) => {
        if (current && uniqueProjects.some((p) => p.project_id === current)) return current;
        const ordered = [...uniqueProjects].sort(
          (a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
        );
        return ordered[0]?.project_id || "";
      });
    } catch (err) {
      notify(err instanceof Error ? err.message : "Unable to load workspace data", true);
    }
  }, [notify, onSessionChange]);

  // A signed-in user opening an invitation link joins the project without signing out.
  useEffect(() => {
    const token = new URLSearchParams(window.location.search).get("invitation");
    if (!token) return;
    window.history.replaceState(null, "", window.location.pathname);
    api("/api/v1/auth/invitations/accept", { method: "POST", body: JSON.stringify({ token }) })
      .then(async () => { notify("Invitation accepted: you joined the project."); await refreshAll(); })
      .catch((err) => notify(`Invitation not accepted: ${err instanceof Error ? err.message : "unknown error"}`, true));
  }, [notify, refreshAll]);

  // Several loads can be in flight when someone clicks through tasks quickly: only the latest task's data is shown.
  const loadingTask = useRef<string | null>(null);
  const loadTaskData = useCallback(
    async (taskId: string, userId: string) => {
      loadingTask.current = taskId;
      try {
        const [reqVersions, taskSnapshots, contextRec, toolOps] = await Promise.all([
          api<RequirementVersion[]>(`/api/tasks/${taskId}/requirement-versions`).catch(() => []),
          api<ProjectSnapshot[]>(`/api/tasks/${taskId}/snapshots`).catch(() => []),
          api<ContextReconstruction>(`/api/tasks/${taskId}/context-reconstruction`).catch(() => null),
          api<ToolOperation[]>(`/api/tasks/${taskId}/tool-operations?user_id=${encodeURIComponent(userId)}`).catch(
            () => [],
          ),
        ]);
        if (loadingTask.current !== taskId) return;
        setVersions(reqVersions);
        setSnapshots(taskSnapshots);
        setReconstruction(contextRec);
        setToolOperations(toolOps);

        const latest = reqVersions[reqVersions.length - 1];
        if (latest) {
          const [verFindings, verQuestions] = await Promise.all([
            api<RequirementFinding[]>(`/api/requirements/${latest.requirement_version_id}/findings`).catch(() => []),
            api<ClarificationQuestion[]>(`/api/requirements/${latest.requirement_version_id}/questions`).catch(
              () => [],
            ),
          ]);
          if (loadingTask.current !== taskId) return;
          setFindings(verFindings);
          setQuestions(verQuestions);
        } else {
          setFindings([]);
          setQuestions([]);
        }
      } catch (err) {
        notify(err instanceof Error ? err.message : "Unable to load task details", true);
      }
    },
    [notify],
  );

  const decideRoute = useCallback(
    async (policy: "fixed" | "cost_transfer", execClass: "CENTRAL" | "LOCAL") => {
      try {
        const decision = await api<RoutingDecision>("/api/routing/decide", {
          method: "POST",
          body: JSON.stringify({
            policy,
            execution_class: execClass,
            task_features: { prefer_local: execClass === "LOCAL" },
          }),
        });
        setRoutingDecision(decision);
        return decision;
      } catch (err) {
        notify(err instanceof Error ? err.message : "Routing decision failed", true);
        return null;
      }
    },
    [notify],
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void refreshAll();
      void decideRoute("fixed", "CENTRAL");
    }, 0);
    return () => window.clearTimeout(timer);
  }, [refreshAll, decideRoute]);

  const activeTask = tasks.find((t) => t.task_id === selectedTaskId) || null;
  const activeProject =
    projects.find((p) => p.project_id === (activeTask?.project_id || selectedProjectId)) || null;
  const activeRole = session.projects.find((p) => p.project_id === activeProject?.project_id)?.role ?? null;
  const roleConsole = consoleFor(activeRole);
  const can = capabilities(activeRole);
  // A role only reaches its own views; anything else (a stale URL, a project switch) lands on the role's home.
  const view: View = requestedView && viewsFor(activeRole).includes(requestedView) ? requestedView : roleConsole.home;

  useEffect(() => {
    const base = activeProject ? `/p/${activeProject.project_id}/${view}` : "/";
    const path = view === "workspace" && activeTask ? `${base}/t/${activeTask.task_id}` : base;
    if (window.location.pathname === path) return;
    // Opening a task thread is a step the browser's Back button undoes; other changes just keep the URL true.
    if (readLocation().taskId !== (view === "workspace" ? activeTask?.task_id ?? null : null) && activeTask) {
      window.history.pushState(null, "", path);
    } else {
      window.history.replaceState(null, "", path);
    }
  }, [activeProject, view, activeTask]);

  useEffect(() => {
    const onPop = () => {
      const location = readLocation();
      setSelectedTaskId(location.taskId);
      setRequestedView(location.view);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const selectProject = useCallback((projectId: string) => {
    setSelectedProjectId(projectId);
    setSelectedTaskId(null);
    setRequestedView(null);
  }, []);

  const handleSelectTask = useCallback((taskId: string | null) => {
    setSelectedTaskId(taskId);
    setShowActivity(false);
    setChildText("");
    setChildAttachments([]);
    // Nothing from the previous task may show in the next one's thread.
    setVersions([]);
    setFindings([]);
    setQuestions([]);
    setSnapshots([]);
    setReconstruction(null);
    setToolOperations([]);
    setShowToolRunner(false);
    setChildPending(null);
  }, []);

  useEffect(() => {
    if (!activeTask) return;
    const timer = window.setTimeout(() => {
      void loadTaskData(activeTask.task_id, activeTask.user_id);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [activeTask, loadTaskData]);

  /** A local reply (commands, tool output) in the thread it was typed in: the workspace, or a task's thread. */
  const say = (text: string, userText?: string, taskId: string | null = null) => setChatLog((log) => [
    ...log, ...(userText ? [{ id: `u-${Date.now()}`, role: "user" as const, text: userText, taskId }] : []),
    { id: `s-${Date.now()}`, role: "assistant" as const, text, model: "Secure Token", taskId }]);

  /** /help, /tool, /service and @agent run without going through intake. Returns true when handled. `task` is the
   *  task whose thread the command was typed in (null in the workspace thread). */
  const runCommand = async (text: string, task: Task | null): Promise<boolean> => {
    const where = task?.task_id ?? null;
    if (text === "/help") {
      say(["**What you can type**", "- A question (\"how does checkout work?\", \"what's the progress?\") gets a chat reply.",
           "- Work (\"fix the TypeError in cart.py\", \"add CSV export\") becomes a task: a progress card here, and its own thread.",
           "- `@path/to/file.py` points the task at that file (agents start there).",
           "- `@agent:` lists the agents (built-in roles and your custom agents); in a task's thread, "
           + "`@agent:TESTER add a test for the empty cart` asks that agent to do one thing.",
           "- `#` lists the tools (type `#read` for read_file). In the workspace thread the read-only tools browse the "
           + "repository; in a task's thread every tool runs on that task.",
           "- `/service` lists this project's local services; owners and admins can `/service start <name>` / `stop` / `logs`.",
           "- \"quoted text\" in a request is kept word for word as a requirement.",
           "- 📎 Attach adds files (text, code, PDF, DOCX, images, ZIP; 25 MB each)."].join("\n"), text, where);
      return true;
    }
    const parsedTool = parseToolCommand(text);
    if (parsedTool) {
      const tool = ["", parsedTool.name] as const;
      const args = parsedTool.args;
      const result = task
        ? await api<{ status: string; output?: unknown }>("/api/tools/execute", {
          method: "POST", body: JSON.stringify({ task_id: task.task_id, user_id: session.account.user_id,
                                                 tool_name: tool[1], arguments: args }) })
        : await api<{ status: string; output?: unknown }>(`/api/v1/projects/${activeProject?.project_id}/tools/execute`, {
          method: "POST", body: JSON.stringify({ tool_name: tool[1], arguments: args }) });
      const output = typeof result.output === "string" ? result.output : JSON.stringify(result.output ?? "", null, 2);
      say(`\`${tool[1]}\` → **${result.status.toLowerCase()}**\n\n\`\`\`\n${output.slice(0, 4000)}\n\`\`\``, text, where);
      if (task) await loadTaskData(task.task_id, task.user_id);
      return true;
    }
    const design = /^\/design\s+(diagram|icon|logo|illustration|mockup|chart)\s+([\s\S]{5,})$/i.exec(text);
    if (/^\/design\b/i.test(text) && !design) {
      say("Use `/design <kind> <brief>`, kind one of diagram, icon, logo, illustration, mockup, chart. "
          + "Example: `/design diagram login -> dashboard -> settings`.", text, where);
      return true;
    }
    if (design) {
      if (!activeProject) { notify("Open a project first.", true); return true; }
      const made = await api<{ artifact_id: string; fallback_reason: string | null }>(
        `/api/v1/projects/${activeProject.project_id}/designs`, {
          method: "POST", body: JSON.stringify({ kind: design[1].toUpperCase(), brief: design[2].trim(),
                                                 task_id: task?.task_id ?? null }) });
      const url = `/api/v1/projects/${activeProject.project_id}/designs/${made.artifact_id}/content`;
      say(`**${design[1].toLowerCase()}** generated${made.fallback_reason ? " (as SVG)" : ""}.\n\n![${design[2].trim().slice(0, 60)}](${url})\n\n[Open full size](${url}) · it is also listed under Designs.`, text, where);
      return true;
    }
    const service = /^\/service(?:\s+(list|start|stop|logs))?(?:\s+([a-z0-9-]+))?\s*$/.exec(text);
    if (service) {
      if (!activeProject) { notify("Open a project first.", true); return true; }
      const base = `/api/v1/projects/${activeProject.project_id}/services`;
      const action = service[1] ?? "list";
      type Svc = { name: string; command: string; status: string; url: string | null; exit_code: number | null };
      if (action === "list" || !service[2]) {
        const found = await api<{ enabled: boolean; can_manage: boolean; services: Svc[] }>(base);
        const rows = found.services.map((s) => `- **${s.name}** (\`${s.command}\`): ${s.status.toLowerCase()}`
                                         + (s.url ? `, ${s.url}` : "") + (s.exit_code !== null ? `, exit ${s.exit_code}` : ""));
        say([rows.length ? "**Local services**" : "No local services are registered for this project yet.", ...rows,
             found.enabled ? "" : "_Starting services is turned off on this machine (ST_ALLOW_LOCAL_SERVICES)._",
             found.can_manage ? "Use `/service start <name>`, `/service stop <name>` or `/service logs <name>`." : ""]
          .filter(Boolean).join("\n"), text, where);
        return true;
      }
      if (action === "logs") {
        const logs = await api<{ lines: string[] }>(`${base}/${service[2]}/logs`);
        say(`**${service[2]}** (last lines)\n\n\`\`\`\n${logs.lines.slice(-40).join("\n") || "(no output yet)"}\n\`\`\``, text, where);
        return true;
      }
      const result = await api<Svc>(`${base}/${service[2]}/${action}`, { method: "POST" });
      say(`**${result.name}** is ${result.status.toLowerCase()}${result.url ? ` at ${result.url}` : ""}.`, text, where);
      return true;
    }
    const agent = /^@agent:([\w-]+)\s+([\s\S]+)$/.exec(text);
    if (agent) {
      if (!task) {
        say("Agents work on a task. Describe the work here to start one, or open a task's thread and ask the agent "
            + "there.", text, where);
        return true;
      }
      const run = await api<{ role: string; write_paths: string[] }>(`/api/v1/tasks/${task.task_id}/agent-runs`, {
        method: "POST", body: JSON.stringify(AGENT_ROLES.includes(agent[1].toUpperCase())
          ? { role: agent[1].toUpperCase(), instruction: agent[2] } : { agent_name: agent[1], instruction: agent[2] }) });
      setFeedPoke((n) => n + 1);
      setShowActivity(true);
      say(`Asked the **${run.role.toLowerCase().replace(/_/g, " ")}** agent. Its steps show under "See agent activity".`
          + (run.write_paths.length ? ` It may change: ${run.write_paths.join(", ")}.` : " It is read-only."), text, where);
      return true;
    }
    return false;
  };

  const commandFailed = (err: unknown, text: string, where: string | null) => {
    const message = err instanceof Error ? err.message : "Command failed";
    say(`**Could not run that.** ${message}`
        + (message.includes("SNAPSHOT_NOT_APPROVED") || message.includes("approved")
          ? "\n\nAgents change code only after the spec and the PRE snapshot are approved (Approvals page)." : "")
        + (message.includes("tag the files") ? "\n\nType `@` and pick the files the implementer may change." : ""),
        text, where);
  };

  const tags = (text: string) => ({
    tagged_files: Array.from(text.matchAll(/(?:^|\s)@([\w./-]+\.\w+)/g), (m) => m[1]),
    tagged_text: Array.from(text.matchAll(/"([^"]{3,400})"/g), (m) => m[1]),
  });

  /** A message in the open task's own thread: attachments go to the task's inputs, the text to its thread. */
  const sendToTask = async () => {
    const task = activeTask;
    const text = childText.trim();
    if (!task || (!text && childAttachments.length === 0) || childSubmitting) return;
    setChildSubmitting(true);
    setChildText("");
    try {
      if (text.startsWith("/") || text.startsWith("@agent:")) {
        try {
          if (await runCommand(text, task)) return;
        } catch (err) {
          commandFailed(err, text, task.task_id);
          return;
        }
      }
      if (childAttachments.length) {
        const form = new FormData();
        childAttachments.forEach((file) => form.append("files", file));
        const stored = await api<{ file_name: string; status: string; rejection_reason: string | null }[]>(
          `/api/v1/tasks/${task.task_id}/inputs`, { method: "POST", body: form });
        setChildAttachments([]);
        const rejected = stored.filter((f) => f.status === "REJECTED");
        if (rejected.length) notify(rejected.map((f) => `${f.file_name}: ${f.rejection_reason}`).join("; "), true);
      }
      if (text) {
        setChildPending(text);
        await api(`/api/v1/tasks/${task.task_id}/messages`, { method: "POST", body: JSON.stringify({ text, ...tags(text) }) });
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : "Could not send the message", true);
    } finally {
      setChildPending(null);
      setChildSubmitting(false);
      setChildPoke((n) => n + 1);
      void loadTaskData(task.task_id, task.user_id);
    }
  };

  /** A message in the workspace thread. It never waits for the model: questions are answered and work becomes
   *  task cards in the background, so the next message can be typed at once. */
  const handleSubmitPrompt = async () => {
    let text = promptText.trim();
    if ((!text && attachments.length === 0) || submitting) return;
    // "@agent:NAME do X" in the workspace: there is no task yet, so the request itself starts one (or is answered
    // in chat if it is a question). The named agent is then asked in that task's thread once its spec is approved.
    const mention = /^@agent:([\w-]+)\s+([\s\S]+)$/.exec(text);
    if (mention) {
      notify(`No task is open, so this starts one. Ask @agent:${mention[1]} in the task's thread once its spec is approved.`);
      text = mention[2].trim();
    }
    if (text.startsWith("/")) {
      setSubmitting(true);
      try {
        if (await runCommand(text, null)) { setPromptText(""); return; }
      } catch (err) {
        commandFailed(err, text, null);
        setPromptText("");
        return;
      } finally {
        setSubmitting(false);
      }
    }
    const { tagged_files: taggedFiles, tagged_text: taggedText } = tags(text);
    if (activeProject && attachments.length === 0) {
      setSubmitting(true);
      setPendingText(text);
      setPromptText("");
      try {
        await api(`/api/v1/projects/${activeProject.project_id}/messages`, {
          method: "POST", body: JSON.stringify({ text, tagged_files: taggedFiles, tagged_text: taggedText }) });
      } catch (err) {
        notify(err instanceof Error ? err.message : "Could not send the message", true);
      } finally {
        setPendingText(null);
        setSubmitting(false);
        setThreadPoke((n) => n + 1);
        void refreshAll();
      }
      return;
    }
    setSubmitting(true);
    let analysedTaskId: string | null = null;
    const run = newRun();
    runRef.current = run;
    try {
      let targetProject = activeProject;
      if (!targetProject) {
        if (!session.account.can_create_project) {
          notify("You are not in a project yet. Ask the organization owner or a project admin to add you.", true);
          return;
        }
        const created = await api<{ project_id: string }>("/api/v1/projects", {
          method: "POST",
          body: JSON.stringify({ name: "My workspace" }),
        });
        await refreshAll();
        targetProject = { project_id: created.project_id } as Project;
      }
      const created = await api<Task>("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          project_id: targetProject.project_id,
          user_id: session.account.user_id,
          raw_request: text || `Review the attached files: ${attachments.map((f) => f.name).join(", ")}`,
        }),
      });
      setPromptText("");
      if (taggedFiles.length) {
        await api(`/api/v1/tasks/${created.task_id}/inputs/tagged`, {
          method: "POST", body: JSON.stringify({ paths: taggedFiles }) });
      }
      if (attachments.length) {
        const form = new FormData();
        attachments.forEach((file) => form.append("files", file));
        const stored = await api<{ file_name: string; status: string; rejection_reason: string | null }[]>(
          `/api/v1/tasks/${created.task_id}/inputs`, { method: "POST", body: form });
        setAttachments([]);
        const rejected = stored.filter((f) => f.status === "REJECTED");
        if (rejected.length) notify(rejected.map((f) => `${f.file_name}: ${f.rejection_reason}`).join("; "), true);
      }
      handleSelectTask(created.task_id);
      analysedTaskId = created.task_id;
      setAnalyzingTaskId(created.task_id);
      setAnalysisErrors((errors) => { const next = { ...errors }; delete next[created.task_id]; return next; });
      const analysis = await api<{ executable: boolean; kind: string; markdown: string }>(
        `/api/tasks/${created.task_id}/analyze-review?allow_no_repo=true`, { method: "POST", ...run.init });
      await refreshAll();
      await loadTaskData(created.task_id, created.user_id);
      notify(analysis.executable ? `${analysis.kind} request analyzed: the spec is ready for review`
        : "Answered: nothing to approve or execute for this request.");
    } catch (err) {
      if (wasStopped(err)) {
        notify("Stopped. The task is kept; open it and choose Analyze again when you are ready.");
      } else {
        const msg = err instanceof Error ? err.message : "Repository analysis or model review failed";
        if (analysedTaskId) {
          const failedTask = analysedTaskId;
          setAnalysisErrors((errors) => ({ ...errors, [failedTask]: msg }));
        }
        notify(msg, true);
      }
      await refreshAll();
    } finally {
      runRef.current = null;
      setSubmitting(false);
      setAnalyzingTaskId(null);
    }
  };

  /** The top-bar Refresh: projects, tasks and session, the open task, the notifications and the open page. */
  const refreshEverything = async () => {
    await refreshAll();
    if (activeTask) await loadTaskData(activeTask.task_id, activeTask.user_id);
    window.dispatchEvent(new Event("st:refresh"));
    setThreadPoke((n) => n + 1);
    setChildPoke((n) => n + 1);
    setFeedPoke((n) => n + 1);
    setPageRefresh((n) => n + 1);
    notify("Refreshed.");
  };

  /** Stop button: abandons the model call this screen is waiting on, and stops the active task's agents. */
  const stopWork = async () => {
    const run = runRef.current;
    if (run) await run.stop();
    if (!run && activeTask) {
      try {
        const result = await api<{ stopped_steps: string[]; stopped_requests: number }>(
          `/api/v1/tasks/${activeTask.task_id}/stop`, { method: "POST" });
        const count = result.stopped_steps.length + result.stopped_requests;
        notify(count ? `Stopping ${count} running step${count === 1 ? "" : "s"}.` : "Nothing is running on this task.");
        await loadTaskData(activeTask.task_id, activeTask.user_id);
      } catch (err) {
        notify(err instanceof Error ? err.message : "Could not stop the task", true);
      }
    }
  };

  const signOut = async () => {
    // Signing out stops your running work; say so first when there is any.
    const running = await api<{ running_tasks: number }>("/api/v1/me/running-work").catch(() => ({ running_tasks: 0 }));
    if (running.running_tasks > 0 && !window.confirm(
      `Signing out stops ${running.running_tasks} running task${running.running_tasks === 1 ? "" : "s"}. Sign out anyway?`)) return;
    try {
      await api("/api/v1/auth/logout", { method: "POST" });
    } finally {
      onSessionChange(null);
    }
  };

  const toggleRoutingPolicy = () => {
    const next = routingPolicy === "fixed" ? "cost_transfer" : "fixed";
    setRoutingPolicy(next);
    void decideRoute(next, executionClass);
  };

  return (
    <div className="gemini-shell">
      <Sidebar
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((prev) => !prev)}
        console={roleConsole}
        projects={projects}
        projectRoles={Object.fromEntries(session.projects.map((p) => [p.project_id, p.role]))}
        selectedProjectId={activeProject?.project_id ?? selectedProjectId}
        onSelectProject={selectProject}
        view={view}
        onSelectView={setRequestedView}
        tasks={view === "workspace" && can.createTask
          ? tasks.filter((t) => t.project_id === activeProject?.project_id)
          : null}
        selectedTaskId={selectedTaskId}
        onSelectTask={handleSelectTask}
        canCreateTask={can.createTask}
      />

      <div className="gemini-main">
        <header className="gemini-topbar">
          <div className="topbar-brand">
            <SparkleIcon size={20} />
            <span className="brand-title">Secure Token</span>
            {activeProject && <span className="brand-pill">{activeProject.name}</span>}
            {activeProject && <span className="badge accent">{activeRole ?? "NO ACCESS"}</span>}
          </div>

          <div className="topbar-actions">
            {routingDecision && (
              <button
                type="button"
                className="route-chip"
                onClick={toggleRoutingPolicy}
                title="Switch routing policy"
              >
                <span>{routingDecision.provider_id}</span>
                <span>·</span>
                <span>{routingDecision.model_id}</span>
              </button>
            )}

            <NotificationBell />

            <button type="button" className="btn-secondary" onClick={toggleTheme}
                    aria-label="Toggle color theme" title="Toggle color theme">
              {theme === "light" ? "Dark" : "Light"}
            </button>

            <button
              type="button"
              className="icon-btn"
              onClick={() => void refreshEverything()}
              title="Refresh"
              aria-label="Refresh workspace"
            >
              <RefreshIcon />
            </button>

            <button
              type="button"
              className={`icon-btn${drawer === "settings" ? " active" : ""}`}
              onClick={() => setDrawer((prev) => (prev === "settings" ? "none" : "settings"))}
              title="Settings"
              aria-label="Settings"
            >
              <SettingsIcon />
            </button>
          </div>
        </header>

        {banner && (
          <div className={`status-banner ${banner.isError ? "error" : "info"}`} role="alert">
            <span>{banner.text}</span>
            <button type="button" className="collapse-toggle" onClick={() => setBanner(null)}>
              Dismiss
            </button>
          </div>
        )}

        {view === "workspace" ? (
          <div className={`workspace-split${activeTask ? " has-task" : ""}`}>
            <section className="thread-pane parent-pane" aria-label="Workspace thread">
              <main className="copilot-scroll">
                {activeProject ? (
                  <ThreadView projectId={activeProject.project_id} taskId={null} refreshKey={threadPoke}
                              pendingText={pendingText} activeTaskId={activeTask?.task_id ?? null}
                              onOpenTask={(taskId) => handleSelectTask(taskId)}
                              emptyState={<CopilotStream
                can={can}
                displayName={session.account.display_name}
                recentTasks={tasks.filter((t) => t.project_id === activeProject.project_id).slice(0, 3)}
                onOpenTask={(taskId) => handleSelectTask(taskId)}
                activeProject={activeProject}
                activeTask={null}
                analyzing={false}
                analysisError={null}
                versions={versions}
                findings={findings}
                questions={questions}
                snapshots={snapshots}
                reconstruction={reconstruction}
                toolOperations={toolOperations}
                routingDecision={routingDecision}
                taskChatResponse={null}
                showToolRunner={showToolRunner}
                onToggleToolRunner={() => setShowToolRunner((prev) => !prev)}
                onPromptSuggestion={(text) => setPromptText(text)}
                onOpenSettings={() => setDrawer("settings")}
                onRefreshTaskData={loadTaskData}
                onRefreshAll={refreshAll}
                onNotify={notify}
              />} />
                ) : <CopilotStream
                can={can}
                displayName={session.account.display_name}
                activeProject={activeProject}
                activeTask={null}
                analyzing={false}
                analysisError={null}
                versions={versions}
                findings={findings}
                questions={questions}
                snapshots={snapshots}
                reconstruction={reconstruction}
                toolOperations={toolOperations}
                routingDecision={routingDecision}
                taskChatResponse={null}
                showToolRunner={showToolRunner}
                onToggleToolRunner={() => setShowToolRunner((prev) => !prev)}
                onPromptSuggestion={(text) => setPromptText(text)}
                onOpenSettings={() => setDrawer("settings")}
                onRefreshTaskData={loadTaskData}
                onRefreshAll={refreshAll}
                onNotify={notify}
              />}
                <ChatThread messages={chatLog.filter((m) => !m.taskId)} waiting={chatWaiting}
                            projectId={activeProject?.project_id ?? null} />
              </main>
              {activeProject && !can.createTask ? (
                <div className="composer-dock">
                  <p className="composer-disclaimer" role="note">
                    {activeRole === "VIEWER" ? "Read-only role: open a task (Task threads) to follow it and ask about it."
                      : activeRole === "REVIEWER" ? "Reviewers do not start work. Open a task to comment on it, answer its questions and approve it."
                      : "You are not a member of this project."}
                  </p>
                </div>
              ) : (
                <Composer
                  promptText={promptText}
                  onChangePrompt={setPromptText}
                  onSubmitPrompt={handleSubmitPrompt}
                  activeProject={activeProject}
                  activeTask={null}
                  routingPolicy={routingPolicy}
                  showToolRunner={showToolRunner}
                  onToggleToolRunner={() => setShowToolRunner((prev) => !prev)}
                  onToggleRoutingPolicy={toggleRoutingPolicy}
                  onOpenSettings={() => setDrawer("settings")}
                  submitting={submitting}
                  onStop={stopWork}
                  attachments={attachments}
                  onAttach={(files) => setAttachments((current) => [...current, ...files].slice(0, 20))}
                  onRemoveAttachment={(index) => setAttachments((current) => current.filter((_, i) => i !== index))}
                />
              )}
            </section>

            {activeTask && activeProject && (
              <section className="thread-pane task-pane" aria-label={`Task thread: ${activeTask.raw_request.slice(0, 80)}`}>
                <header className="task-pane-head">
                  <button type="button" className="thread-back" onClick={() => handleSelectTask(null)}>
                    ← Back to the workspace thread</button>
                  <div className="task-pane-title">{activeTask.raw_request.split("\n")[0].slice(0, 140)}</div>
                  {can.createTask && !["COMPLETED", "ANSWERED", "FAILED", "CANCELLED", "REJECTED", "CLOSED"].includes(activeTask.state) && (
                    <button type="button" className="btn-secondary btn-small" title="Stop every agent step still running on this task"
                            onClick={() => void stopWork()}>Stop task</button>
                  )}
                </header>
                <main className="copilot-scroll">
                  <CopilotStream
                key={activeTask.task_id}
                can={can}
                activeProject={activeProject}
                activeTask={activeTask}
                analyzing={analyzingTaskId === activeTask.task_id}
                analysisError={analysisErrors[activeTask.task_id] ?? null}
                versions={versions}
                findings={findings}
                questions={questions}
                snapshots={snapshots}
                reconstruction={reconstruction}
                toolOperations={toolOperations}
                routingDecision={routingDecision}
                taskChatResponse={null}
                showToolRunner={showToolRunner}
                onToggleToolRunner={() => setShowToolRunner((prev) => !prev)}
                onPromptSuggestion={(text) => setPromptText(text)}
                onOpenSettings={() => setDrawer("settings")}
                onRefreshTaskData={loadTaskData}
                onRefreshAll={refreshAll}
                onNotify={notify}
              />
                  <ThreadView key={activeTask.task_id} projectId={activeProject.project_id} taskId={activeTask.task_id}
                              refreshKey={childPoke} pendingText={childPending}
                              activityToggle={
                                <AgentActivity open={showActivity} onToggle={() => setShowActivity((v) => !v)}>
                                  <AgentFeed key={activeTask.task_id} taskId={activeTask.task_id} refreshKey={feedPoke}
                                             projectId={activeTask.project_id} />
                                </AgentActivity>} />
                  <ChatThread messages={chatLog.filter((m) => m.taskId === activeTask.task_id)} waiting={false}
                              projectId={activeProject.project_id} />
                </main>
                <Composer
                  promptText={childText}
                  onChangePrompt={setChildText}
                  onSubmitPrompt={sendToTask}
                  activeProject={activeProject}
                  activeTask={activeTask}
                  routingPolicy={routingPolicy}
                  showToolRunner={showToolRunner}
                  onToggleToolRunner={() => setShowToolRunner((prev) => !prev)}
                  onToggleRoutingPolicy={toggleRoutingPolicy}
                  onOpenSettings={() => setDrawer("settings")}
                  submitting={childSubmitting}
                  onStop={stopWork}
                  placeholder={activeRole === "REVIEWER" ? "Comment for the task's owner, or answer its questions"
                    : "Reply in this task's thread: answers, @agent:, #tools"}
                  attachments={childAttachments}
                  onAttach={(files) => setChildAttachments((current) => [...current, ...files].slice(0, 20))}
                  onRemoveAttachment={(index) => setChildAttachments((current) => current.filter((_, i) => i !== index))}
                />
              </section>
            )}
          </div>
        ) : (
          <main className="copilot-scroll">
            {view === "projects" ? (
              <ProjectsPage session={session} role={activeRole} projects={projects}
                            selectedProjectId={activeProject?.project_id ?? ""}
                            onSelectProject={selectProject} onRefresh={refreshAll} onNotify={notify} />
            ) : (
              <ConsoleView key={`${view}-${pageRefresh}`} view={view} props={{
                session, role: activeRole, activeProject, tasks, activeTask,
                onSelectTask: handleSelectTask, onNavigate: setRequestedView, onNotify: notify,
              }} />
            )}
          </main>
        )}
      </div>

      <ReauthDialog totpEnabled={session.account.totp_enabled} />
      <TopBarDrawers
        drawer={drawer}
        onClose={() => setDrawer("none")}
        session={session}
        onSignOut={signOut}
        routingPolicy={routingPolicy}
        executionClass={executionClass}
        onChangeRoutingConfig={(policy, execClass) => {
          setRoutingPolicy(policy);
          setExecutionClass(execClass);
          void decideRoute(policy, execClass);
        }}
        onDecideRoute={decideRoute}
        onRefresh={refreshAll}
        onNotify={notify}
        projectId={activeProject?.project_id ?? null}
      />
    </div>
  );
}

/** "See agent activity": the agents' steps and tool calls stay folded away until someone asks to see them. */
function AgentActivity({ open, onToggle, children }: { open: boolean; onToggle: () => void; children: ReactNode }) {
  return (
    <div className="agent-activity">
      <button type="button" className="activity-toggle" aria-expanded={open} onClick={onToggle}>
        {open ? "Hide agent activity" : "See agent activity"}
      </button>
      {open && children}
    </div>
  );
}

function ConsoleView({ view, props }: { view: Exclude<View, "workspace" | "projects">; props: ConsoleProps }) {
  switch (view) {
    case "overview": return <OverviewPage {...props} />;
    case "tasks": return <TasksPage {...props} />;
    case "approvals": return <GovernancePage {...props} />;
    case "team": return <TeamPage {...props} />;
    case "agents": return <AgentsPage {...props} />;
    case "usage": return <UsagePage {...props} />;
    case "security": return <SecurityPage {...props} />;
    case "feedback": return <FeedbackPage {...props} />;
      case "inbox": return <InboxPage {...props} />;
      case "studio": return <StudioPage {...props} />;
    case "insurance": return <InsurancePage {...props} />;
  }
}
