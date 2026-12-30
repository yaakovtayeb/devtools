/**
 * @mention autocomplete — PURE helpers (no React, no fetching) so every piece is unit-testable
 * (see mentions.test.ts). The component lives in components/MentionTextarea.tsx.
 *
 * Suggestions come from GitHub's own per-repo `mentionableUsers` (collaborators plus anyone already
 * in the thread), searched server-side so a large org costs one small query per keystroke. The
 * factory agent's login (portal config `agentLogin`) is always pinned first, so nobody has to
 * remember the bot's handle.
 */
import type { GitHubClient } from "../github/types";

export interface MentionUser {
  login: string;
  name: string;
  avatarUrl: string;
  /** True for the factory agent (pinned first, badged). */
  agent?: boolean;
}

/** The `@query` the caret is currently inside: `start` is the index of the `@`. */
export interface ActiveMention {
  start: number;
  query: string;
}

/** GitHub logins: letters, digits and single hyphens, max 39 chars. */
const LOGIN_CHARS = /[A-Za-z0-9-]/;

/**
 * The mention being typed at `caret`, or null. The `@` must start the text or follow whitespace or
 * an opening bracket/quote — so `me@example.com` and `foo@bar` never open the picker.
 */
export function activeMention(text: string, caret: number): ActiveMention | null {
  const before = text.slice(0, Math.max(0, Math.min(caret, text.length)));
  const m = /(^|[\s(\[{"'])@([A-Za-z0-9-]{0,39})$/.exec(before);
  if (!m) return null;
  return { start: before.length - m[2].length - 1, query: m[2] };
}

/**
 * Replace the `@query` at `mention` (plus any login characters right after the caret, when editing
 * mid-word) with `@login ` and return the new text and caret position.
 */
export function insertMention(
  text: string,
  mention: ActiveMention,
  caret: number,
  login: string,
): { text: string; caret: number } {
  let end = caret;
  while (end < text.length && LOGIN_CHARS.test(text[end])) end++;
  const insert = `@${login} `;
  const rest = text.slice(end).replace(/^ /, "");
  return { text: text.slice(0, mention.start) + insert + rest, caret: mention.start + insert.length };
}

/** Words that find the agent even when its login doesn't contain them (`@bot`, `@factory`, `@agent`). */
const AGENT_ALIASES = ["agent", "bot", "factory"];

/** Whether the pinned agent matches what the user typed after `@`. */
export function agentMatches(agentLogin: string, query: string): boolean {
  if (!agentLogin) return false;
  const q = query.toLowerCase();
  return !q || agentLogin.toLowerCase().includes(q) || AGENT_ALIASES.some((a) => a.startsWith(q));
}

/** Agent first (when it matches), then GitHub's results without the agent repeated, capped at `limit`. */
export function mergeSuggestions(
  agentLogin: string,
  query: string,
  users: MentionUser[],
  limit = 8,
): MentionUser[] {
  const agentKey = agentLogin.toLowerCase();
  const found = users.find((u) => u.login.toLowerCase() === agentKey);
  const out: MentionUser[] = [];
  if (agentMatches(agentLogin, query)) {
    out.push({ login: agentLogin, name: found?.name || "Factory agent", avatarUrl: found?.avatarUrl ?? "", agent: true });
  }
  for (const u of users) {
    if (u.login.toLowerCase() === agentKey) continue;
    out.push(u);
  }
  return out.slice(0, limit);
}

export const MENTIONABLE_USERS_QUERY = /* GraphQL */ `
query MentionableUsers($owner: String!, $name: String!, $q: String, $first: Int!) {
  repository(owner: $owner, name: $name) {
    mentionableUsers(first: $first, query: $q) {
      nodes { login name avatarUrl }
    }
  }
}`;

export interface MentionableUsersData {
  repository: {
    mentionableUsers: { nodes: ({ login: string; name: string | null; avatarUrl: string } | null)[] };
  } | null;
}

export function mapMentionable(d: MentionableUsersData): MentionUser[] {
  return (d.repository?.mentionableUsers.nodes ?? [])
    .filter((n): n is NonNullable<typeof n> => !!n?.login)
    .map((n) => ({ login: n.login, name: n.name ?? "", avatarUrl: n.avatarUrl }));
}

/** `owner/name` → GraphQL variables, or null for a malformed repo (no request is made). */
export function mentionVariables(repo: string, query: string, first = 8): Record<string, unknown> | null {
  const [owner, name, ...extra] = repo.split("/");
  if (!owner || !name || extra.length) return null;
  return { owner, name, q: query || null, first };
}

/** Search the repo's mentionable users (served from the client's read cache when repeated). */
export async function fetchMentionable(client: GitHubClient, repo: string, query: string): Promise<MentionUser[]> {
  const vars = mentionVariables(repo, query);
  if (!vars) return [];
  return mapMentionable(await client.graphql<MentionableUsersData>(MENTIONABLE_USERS_QUERY, vars));
}
