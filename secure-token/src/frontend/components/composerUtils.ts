export type Suggestion = { label: string; insert: string; hint: string };

export const AGENT_ROLES = ["CONTEXT_CURATOR", "REVIEWER", "TESTER", "IMPLEMENTER", "PLANNER", "DOC_GENERATOR"];
export const COMMANDS: Suggestion[] = [
  { label: "/help", insert: "/help", hint: "List what you can type here (@file, #tool, @agent, \"quoted text\")" },
  { label: "/service", insert: "/service ", hint: "List, start or stop this project's local services (owners and admins)" },
  { label: "/design", insert: "/design diagram ", hint: "Generate a diagram, icon, logo, illustration, mockup or chart here in the thread" },
  { label: "/tool", insert: "/tool ", hint: "Run one tool on the active task: /tool read_file {\"path\": \"src/app.py\"}" },
];

/** Built-in agent roles plus the project's custom agents, offered after "@" (e.g. "@imp" or "@agent:"). */
export function agentSuggestions(token: string, custom: { name: string; type: string }[]): Suggestion[] {
  const typed = token.replace(/^@(agent:)?/i, "").toLowerCase();
  const builtIn = AGENT_ROLES.map((role) => ({ label: `@agent:${role}`, insert: `@agent:${role} `,
                                              hint: `${role.toLowerCase().replace(/_/g, " ")} (built-in)` }));
  const mine = custom.map((agent) => ({ label: `@agent:${agent.name}`, insert: `@agent:${agent.name} `,
                                        hint: `custom ${agent.type.toLowerCase().replace(/_/g, " ")} agent` }));
  return [...mine, ...builtIn].filter((s) => s.label.slice(7).toLowerCase().startsWith(typed)
                                       || s.hint.startsWith(typed));
}


export type RegistryTool = { name: string; allowed_operation: string;
                      input_schema: { properties?: Record<string, { type?: string }>; required?: string[] } };

/** "#read_file" becomes the runnable command with the tool's required arguments filled in as blanks. */
export function toolSuggestion(tool: RegistryTool): Suggestion {
  const required = tool.input_schema.required ?? [];
  const args = Object.fromEntries(required.map((key) => [key, tool.input_schema.properties?.[key]?.type === "integer" ? 0 : ""]));
  return { label: `#${tool.name}`, insert: `/tool ${tool.name} ${JSON.stringify(args)}`,
           hint: `${tool.allowed_operation === "READ" ? "reads" : "changes"} the task workspace${required.length ? `; needs ${required.join(", ")}` : ""}` };
}

/** The token being typed at the caret: "@pa", "/to" or "#rea", or null. */
export function activeToken(text: string, caret: number): { token: string; start: number } | null {
  const before = text.slice(0, caret);
  const match = /(^|\s)([@/#][^\s]*)$/.exec(before);
  return match ? { token: match[2], start: caret - match[2].length } : null;
}

/** "/tool name {json}" or the short form "/tool read_file D:\path\file.md". Windows backslashes are accepted in
 *  JSON too ({"path":"D:\docs\a.md"} or with doubled quotes). Throws an Error with a message for the user. */
export function parseToolCommand(text: string): { name: string; args: Record<string, unknown> } | null {
  const match = /^\/tool\s+(\w+)\s*([\s\S]*)$/.exec(text.trim());
  if (!match) return null;
  const name = match[1];
  const rest = match[2].trim();
  if (!rest) return { name, args: {} };
  if (!rest.startsWith("{")) {
    // Short form: the rest is a path (quotes optional).
    return { name, args: { path: rest.replace(/^["']+|["']+$/g, "") } };
  }
  const attempts = [rest,
    // Lone backslashes (Windows paths) become escaped ones; valid escapes like \n stay.
    rest.replace(/\\(?!["\\/bfnrtu])/g, "\\\\"),
    rest.replace(/\\/g, "\\\\"),
    // {"path":""D:\x""} - doubled quotes around a pasted, already-quoted path.
    rest.replace(/:\s*""([^"]*)""/g, ':"$1"').replace(/\\/g, "\\\\")];
  for (const attempt of attempts) {
    try {
      const parsed: unknown = JSON.parse(attempt);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return { name, args: parsed as Record<string, unknown> };
    } catch { /* try the next repair */ }
  }
  throw new Error(`The arguments are not valid JSON. Try: /tool ${name} {"path": "src/app.py"} or /tool ${name} src/app.py`);
}
