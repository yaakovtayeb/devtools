/**
 * A Textarea with GitHub-style @mention autocomplete.
 *
 * Typing `@` (at the start, or after whitespace/an opening bracket) opens a picker: the factory agent
 * (portal config `agentLogin`) pinned first, then the repo's mentionable users from GitHub, searched
 * as you type. ArrowUp/ArrowDown move, Enter/Tab insert `@login `, Esc closes. While the picker is
 * closed every key behaves like a plain textarea (arrows still move the caret across lines).
 *
 * The search goes browser → api.github.com with the user's own token, through the client's read
 * cache; a failed or unavailable search (demo mode, no token) quietly leaves just the agent.
 */
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { Avatar, Badge, Combobox, Group, Text, Textarea, useCombobox, type TextareaProps } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import type { GitHubClient } from "../github/types";
import { AGENT_LOGIN } from "../lib/team";
import {
  activeMention,
  fetchMentionable,
  insertMention,
  mergeSuggestions,
  type ActiveMention,
  type MentionUser,
} from "../lib/mentions";

export interface MentionTextareaProps extends Omit<TextareaProps, "value" | "onChange"> {
  value: string;
  onChange: (value: string) => void;
  /** `owner/name` whose mentionable users are suggested. */
  repo: string;
  /** Null (or a mock client) → only the agent is suggested. */
  client: GitHubClient | null;
}

export function MentionTextarea({ value, onChange, repo, client, onKeyDown, ...rest }: MentionTextareaProps) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [caret, setCaret] = useState(0);
  const [dismissed, setDismissed] = useState<number | null>(null);
  const pendingCaret = useRef<number | null>(null);

  const mention: ActiveMention | null = activeMention(value, caret);
  // Esc hides the picker for this `@` only; a new `@` elsewhere opens it again.
  const open = !!mention && dismissed !== mention.start;
  const [query] = useDebouncedValue(mention?.query ?? "", 200);
  const [found, setFound] = useState<{ key: string; users: MentionUser[] }>({ key: "", users: [] });

  useEffect(() => {
    if (!open || !client) return;
    const key = `${repo}\n${query}`;
    let live = true;
    fetchMentionable(client, repo, query).then(
      (users) => live && setFound({ key, users }),
      () => live && setFound({ key, users: [] }),
    );
    return () => {
      live = false;
    };
  }, [open, client, repo, query]);

  // Only show GitHub results that belong to this repo; the agent alone covers the in-flight gap.
  const githubUsers = found.key === `${repo}\n${query}` ? found.users : [];
  const options = open ? mergeSuggestions(AGENT_LOGIN, mention.query, githubUsers) : [];
  const visible = options.length > 0;

  const combobox = useCombobox();
  useEffect(() => {
    if (visible) combobox.openDropdown();
    else combobox.closeDropdown();
  }, [visible, combobox]);
  const optionKey = options.map((o) => o.login).join(",");
  useEffect(() => {
    if (visible) combobox.selectFirstOption();
  }, [visible, optionKey, combobox]);

  // Restore the caret after an insertion re-renders the controlled value.
  useLayoutEffect(() => {
    const el = ref.current;
    if (el && pendingCaret.current !== null) {
      el.setSelectionRange(pendingCaret.current, pendingCaret.current);
      setCaret(pendingCaret.current);
      pendingCaret.current = null;
    }
  }, [value]);

  function pick(login: string) {
    const el = ref.current;
    if (!mention) return;
    const at = el?.selectionStart ?? caret;
    const next = insertMention(value, mention, at, login);
    pendingCaret.current = next.caret;
    onChange(next.text);
    el?.focus();
  }

  function syncCaret() {
    const el = ref.current;
    if (el) setCaret(el.selectionStart ?? 0);
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (visible && !e.nativeEvent.isComposing) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        combobox.selectNextOption();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        combobox.selectPreviousOption();
        return;
      }
      if ((e.key === "Enter" || e.key === "Tab") && !e.shiftKey && combobox.getSelectedOptionIndex() !== -1) {
        e.preventDefault();
        combobox.clickSelectedOption();
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setDismissed(mention?.start ?? null);
        return;
      }
    }
    onKeyDown?.(e);
  }

  return (
    <Combobox store={combobox} onOptionSubmit={pick} position="bottom-start" withinPortal>
      <Combobox.Target withKeyboardNavigation={false} withAriaAttributes>
        <Textarea
          {...rest}
          ref={ref}
          value={value}
          onChange={(e) => {
            onChange(e.currentTarget.value);
            setCaret(e.currentTarget.selectionStart ?? 0);
            setDismissed(null);
          }}
          onSelect={syncCaret}
          onClick={syncCaret}
          onKeyDown={handleKeyDown}
          onBlur={(e) => {
            // Let a click on an option land before the picker closes.
            setTimeout(() => setDismissed(activeMention(e.target.value, e.target.selectionStart ?? 0)?.start ?? null), 150);
            rest.onBlur?.(e);
          }}
          onFocus={(e) => {
            setDismissed(null);
            syncCaret();
            rest.onFocus?.(e);
          }}
        />
      </Combobox.Target>
      <Combobox.Dropdown hidden={!visible}>
        <Combobox.Options aria-label="Mention suggestions">
          {options.map((u) => (
            <Combobox.Option value={u.login} key={u.login}>
              <Group gap="xs" wrap="nowrap">
                <Avatar src={u.avatarUrl || null} size={22} radius="xl" alt="" />
                <Text size="sm" fw={500}>
                  {u.login}
                </Text>
                {u.name ? (
                  <Text size="xs" c="dimmed" truncate>
                    {u.name}
                  </Text>
                ) : null}
                {u.agent ? (
                  <Badge size="xs" variant="light" ml="auto" style={{ flexShrink: 0 }}>
                    Factory agent
                  </Badge>
                ) : null}
              </Group>
            </Combobox.Option>
          ))}
        </Combobox.Options>
      </Combobox.Dropdown>
    </Combobox>
  );
}
