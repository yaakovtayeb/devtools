import { describe, expect, it } from "vitest";
import {
  activeMention,
  agentMatches,
  insertMention,
  mapMentionable,
  mentionVariables,
  mergeSuggestions,
  type MentionUser,
} from "./mentions";

describe("activeMention", () => {
  it("finds a mention at the start, after whitespace or an opening bracket", () => {
    expect(activeMention("@yaa", 4)).toEqual({ start: 0, query: "yaa" });
    expect(activeMention("hi @bo", 6)).toEqual({ start: 3, query: "bo" });
    expect(activeMention("line\n(@x", 8)).toEqual({ start: 6, query: "x" });
  });
  it("opens on a bare @", () => {
    expect(activeMention("hey @", 5)).toEqual({ start: 4, query: "" });
  });
  it("ignores emails and mid-word @", () => {
    expect(activeMention("me@example", 10)).toBeNull();
    expect(activeMention("foo@bar", 7)).toBeNull();
  });
  it("closes once a non-login character follows", () => {
    expect(activeMention("@bob ", 5)).toBeNull();
    expect(activeMention("@bob.", 5)).toBeNull();
  });
  it("uses only the text before the caret", () => {
    expect(activeMention("@bob and more", 2)).toEqual({ start: 0, query: "b" });
  });
});

describe("insertMention", () => {
  it("replaces the query with @login and a space, caret after it", () => {
    expect(insertMention("hi @ya", { start: 3, query: "ya" }, 6, "yaakov")).toEqual({
      text: "hi @yaakov ",
      caret: 11,
    });
  });
  it("swallows the rest of a word being edited and doesn't double the space", () => {
    expect(insertMention("@yaXX please", { start: 0, query: "ya" }, 3, "bot")).toEqual({
      text: "@bot please",
      caret: 5,
    });
  });
});

describe("agentMatches", () => {
  it("matches on empty query, login substring, or an alias prefix", () => {
    expect(agentMatches("acme-factorybot", "")).toBe(true);
    expect(agentMatches("acme-factorybot", "FACTORY")).toBe(true);
    expect(agentMatches("acme-factorybot", "acme")).toBe(true);
    expect(agentMatches("someone-x", "bo")).toBe(true);
    expect(agentMatches("someone-x", "ag")).toBe(true);
    expect(agentMatches("someone-x", "zed")).toBe(false);
  });
  it("never matches an unconfigured agent", () => {
    expect(agentMatches("", "")).toBe(false);
  });
});

describe("mergeSuggestions", () => {
  const users: MentionUser[] = [
    { login: "alice", name: "Alice", avatarUrl: "a" },
    { login: "Acme-FactoryBot", name: "Bot Name", avatarUrl: "b" },
    { login: "bob", name: "", avatarUrl: "c" },
  ];
  it("pins the agent first, keeps GitHub's name/avatar, and drops its duplicate", () => {
    expect(mergeSuggestions("acme-factorybot", "", users).map((u) => [u.login, !!u.agent])).toEqual([
      ["acme-factorybot", true],
      ["alice", false],
      ["bob", false],
    ]);
    expect(mergeSuggestions("acme-factorybot", "", users)[0]).toMatchObject({ name: "Bot Name", avatarUrl: "b" });
  });
  it("labels the agent when GitHub didn't return it", () => {
    expect(mergeSuggestions("acme-factorybot", "", [])[0]).toMatchObject({ name: "Factory agent", agent: true });
  });
  it("omits the agent when the query doesn't match it", () => {
    expect(mergeSuggestions("acme-factorybot", "ali", [users[0]]).map((u) => u.login)).toEqual(["alice"]);
  });
  it("caps the list", () => {
    const many = Array.from({ length: 20 }, (_, i) => ({ login: `u${i}`, name: "", avatarUrl: "" }));
    expect(mergeSuggestions("bot", "", many, 8)).toHaveLength(8);
  });
});

describe("GraphQL plumbing", () => {
  it("builds variables only for a well-formed owner/name", () => {
    expect(mentionVariables("o/r", "ab")).toEqual({ owner: "o", name: "r", q: "ab", first: 8 });
    expect(mentionVariables("o/r", "")).toMatchObject({ q: null });
    expect(mentionVariables("o", "x")).toBeNull();
    expect(mentionVariables("o/r/x", "x")).toBeNull();
  });
  it("maps nodes, skipping nulls and filling a missing name", () => {
    expect(
      mapMentionable({
        repository: { mentionableUsers: { nodes: [null, { login: "a", name: null, avatarUrl: "u" }] } },
      }),
    ).toEqual([{ login: "a", name: "", avatarUrl: "u" }]);
    expect(mapMentionable({ repository: null })).toEqual([]);
  });
});
