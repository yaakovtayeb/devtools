/**
 * /benchmarks — benchmark tasks made from merged, human-approved PRs (spec tasks/005).
 *
 * Candidates: merged PRs of the managed repos (browser GitHub client), eligible rows selectable,
 *   the rest disabled with a reason chip; "Make benchmarks (N)" opens the interface-notes dialog.
 * Benchmarks: one row per task (latest version), with Open / Re-capture / Archive / Restore.
 * Runs: benchmark runs (the runner is phase 3).
 *
 * Everyone signed in can look; the API says whether the caller is a portal admin
 * (`viewer.is_admin`) and enforces it with 403, so non-admins simply don't get the controls.
 * The list polls while any capture is in flight.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Anchor,
  Badge,
  Button,
  Checkbox,
  Code,
  Drawer,
  Group,
  ScrollArea,
  Stack,
  Switch,
  Table,
  Tabs,
  Text,
  Title,
  Tooltip,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconRefresh } from "@tabler/icons-react";
import { useApi } from "../../api/ApiContext";
import type { BenchCreateItem, BenchDetail, BenchList, BenchRunList, BenchTaskSummary } from "../../api/types";
import { useGitHub } from "../../github/GitHubContext";
import { relTime } from "../../lib/format";
import { MANAGED_REPOSITORIES } from "../../lib/team";
import { NoTokenState } from "../../components/NoTokenState";
import { EmptyBlock, ErrorBlock, LoadingBlock } from "../../components/StateBlock";
import {
  ACTIVE_STATUSES,
  buildCandidatesQuery,
  capturedIndex,
  fetchCandidates,
  statusColor,
  taskIdFor,
  type CandidateRow,
} from "./data";
import { MakeBenchmarksDialog } from "./MakeBenchmarksDialog";

const POLL_MS = 10_000;

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function StatusBadge({ status }: { status: string | undefined }) {
  return (
    <Badge color={statusColor(status)} variant="light" radius="sm" style={{ textTransform: "none" }}>
      {status ?? "—"}
    </Badge>
  );
}

export function ReasonChip({ reason }: { reason: string | null }) {
  return reason ? (
    <Badge color="gray" variant="outline" radius="sm" style={{ textTransform: "none" }}>
      {reason}
    </Badge>
  ) : (
    <Badge color="green" variant="light" radius="sm" style={{ textTransform: "none" }}>
      eligible
    </Badge>
  );
}

// --- Candidates ----------------------------------------------------------------------------------

export function CandidatesTable({
  rows,
  selected,
  onToggle,
  captured,
  isAdmin,
  onRecapture,
}: {
  rows: readonly CandidateRow[];
  selected: ReadonlySet<string>;
  onToggle: (key: string) => void;
  captured: Map<string, BenchTaskSummary>;
  isAdmin: boolean;
  onRecapture: (row: CandidateRow) => void;
}) {
  return (
    <Table.ScrollContainer minWidth={820}>
      <Table verticalSpacing={6} fz="sm" highlightOnHover>
        <Table.Thead>
          <Table.Tr>
            {isAdmin ? <Table.Th w={36} /> : null}
            <Table.Th>Repo</Table.Th>
            <Table.Th>PR</Table.Th>
            <Table.Th>Issue</Table.Th>
            <Table.Th>Merged</Table.Th>
            <Table.Th>Files (tests / source)</Table.Th>
            <Table.Th>Eligibility</Table.Th>
            <Table.Th>Captured</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {rows.map((r) => {
            const task = captured.get(taskIdFor(r.repo, r.number));
            const busy = !!task?.latest && ACTIVE_STATUSES.has(task.latest.status);
            return (
              <Table.Tr key={r.key} data-eligible={r.reason ? "false" : "true"}>
                {isAdmin ? (
                  <Table.Td>
                    <Checkbox
                      aria-label={`Select ${r.key}`}
                      checked={selected.has(r.key)}
                      disabled={!!r.reason || !!task}
                      onChange={() => onToggle(r.key)}
                    />
                  </Table.Td>
                ) : null}
                <Table.Td>{r.repo}</Table.Td>
                <Table.Td>
                  <Anchor href={r.url} target="_blank" rel="noreferrer">
                    #{r.number}
                  </Anchor>{" "}
                  {r.title}
                </Table.Td>
                <Table.Td>{r.issue ? `#${r.issue.number}` : "—"}</Table.Td>
                <Table.Td>{relTime(r.mergedAt ?? undefined)}</Table.Td>
                <Table.Td className="tabular">
                  {r.testFiles} / {r.sourceFiles}
                  {r.filesTruncated ? "+" : ""}
                </Table.Td>
                <Table.Td>
                  <ReasonChip reason={r.reason} />
                </Table.Td>
                <Table.Td>
                  {task ? (
                    <Group gap={6} wrap="nowrap">
                      <Text size="sm">v{task.latest_version}</Text>
                      <StatusBadge status={task.latest?.status} />
                      {isAdmin && !r.reason && !busy ? (
                        <Button size="compact-xs" variant="subtle" onClick={() => onRecapture(r)}>
                          Re-capture
                        </Button>
                      ) : null}
                    </Group>
                  ) : (
                    "—"
                  )}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}

function CandidatesTab({
  list,
  onCreate,
}: {
  list: BenchList | null;
  onCreate: (items: BenchCreateItem[]) => Promise<void>;
}) {
  const { client, isMock, validating } = useGitHub();
  const repos = useMemo(() => {
    const fromApi = Object.keys(list?.repos ?? {});
    return fromApi.length ? fromApi : [...MANAGED_REPOSITORIES];
  }, [list]);
  const rulesFor = useCallback((repo: string) => list?.repos?.[repo]?.test_path_rules ?? [], [list]);
  const [rows, setRows] = useState<CandidateRow[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [hasNext, setHasNext] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dialogRows, setDialogRows] = useState<CandidateRow[] | null>(null);
  const q = useMemo(() => buildCandidatesQuery(repos), [repos]);
  const gen = useRef(0);

  const load = useCallback(
    (after: string | null, fresh = false) => {
      if (!client || !list) return;
      const my = ++gen.current;
      setLoading(true);
      setError(null);
      fetchCandidates(client, q, after, rulesFor, { fresh })
        .then((p) => {
          if (my !== gen.current) return;
          setRows((prev) => (after ? [...prev, ...p.rows.filter((r) => !prev.some((x) => x.key === r.key))] : p.rows));
          setCursor(p.endCursor);
          setHasNext(p.hasNextPage);
        })
        .catch((e) => my === gen.current && setError(message(e)))
        .finally(() => my === gen.current && setLoading(false));
    },
    [client, list, q, rulesFor],
  );

  // Load once the bench list (with the rules) has arrived; re-polls of the list don't refetch GitHub.
  const haveList = !!list;
  useEffect(() => {
    if (!client || isMock || validating || !haveList) return;
    load(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, isMock, validating, haveList, q]);

  if (!client || isMock) {
    return <NoTokenState message="Add a GitHub token to list the merged PRs of the managed repositories." />;
  }
  const captured = capturedIndex(list?.items ?? []);
  const isAdmin = !!list?.viewer.is_admin;
  const chosen = rows.filter((r) => selected.has(r.key));
  const toggle = (key: string) =>
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <Stack gap="sm">
      <Group justify="space-between">
        <Text size="sm" c="dimmed">
          Merged PRs in {repos.length ? repos.join(", ") : "no managed repository"}. Eligible: merged, closes exactly one
          issue in the same repo, and changes both test and non-test files.
        </Text>
        <Group gap="xs">
          <Button variant="default" size="xs" leftSection={<IconRefresh size={14} />} onClick={() => load(null, true)}>
            Refresh
          </Button>
          {isAdmin ? (
            <Button size="xs" disabled={!chosen.length} onClick={() => setDialogRows(chosen)}>
              Make benchmarks ({chosen.length})
            </Button>
          ) : null}
        </Group>
      </Group>
      {error ? <ErrorBlock error={error} /> : null}
      {loading && !rows.length ? <LoadingBlock label="Loading merged PRs…" /> : null}
      {!loading && !error && !rows.length ? <EmptyBlock label="No merged PRs found." /> : null}
      {rows.length ? (
        <CandidatesTable
          rows={rows}
          selected={selected}
          onToggle={toggle}
          captured={captured}
          isAdmin={isAdmin}
          onRecapture={(r) => setDialogRows([r])}
        />
      ) : null}
      {hasNext ? (
        <Button variant="default" size="xs" loading={loading} onClick={() => load(cursor)}>
          Load more
        </Button>
      ) : null}
      <MakeBenchmarksDialog
        opened={!!dialogRows}
        rows={dialogRows ?? []}
        onClose={() => setDialogRows(null)}
        onSubmit={async (items) => {
          await onCreate(items);
          setSelected(new Set());
        }}
      />
    </Stack>
  );
}

// --- Benchmarks ----------------------------------------------------------------------------------

export function BenchmarksTable({
  items,
  isAdmin,
  onOpen,
  onRecapture,
  onArchive,
  onRestore,
}: {
  items: readonly BenchTaskSummary[];
  isAdmin: boolean;
  onOpen: (taskId: string) => void;
  onRecapture: (task: BenchTaskSummary) => void;
  onArchive: (taskId: string) => void;
  onRestore: (taskId: string) => void;
}) {
  return (
    <Table.ScrollContainer minWidth={820}>
      <Table verticalSpacing={6} fz="sm" highlightOnHover>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>Task</Table.Th>
            <Table.Th>Version</Table.Th>
            <Table.Th>Status</Table.Th>
            <Table.Th>FAIL_TO_PASS</Table.Th>
            <Table.Th>PASS_TO_PASS</Table.Th>
            <Table.Th>Flaky</Table.Th>
            <Table.Th>Created</Table.Th>
            <Table.Th />
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {items.map((t) => {
            const v = t.latest;
            const busy = !!v && ACTIVE_STATUSES.has(v.status);
            return (
              <Table.Tr key={t.task_id} style={t.archived_at ? { opacity: 0.6 } : undefined}>
                <Table.Td>
                  <Text size="sm" fw={500}>
                    {t.repo}#{t.pr_number}
                  </Text>
                  <Text size="xs" c="dimmed" lineClamp={1}>
                    {v?.title || t.task_id}
                  </Text>
                </Table.Td>
                <Table.Td>v{t.latest_version}</Table.Td>
                <Table.Td>
                  <Tooltip label={v?.invalid_reason} disabled={!v?.invalid_reason} multiline maw={360}>
                    <span>
                      <StatusBadge status={v?.status} />
                    </span>
                  </Tooltip>
                  {t.archived_at ? (
                    <Badge ml={4} color="gray" variant="dot" radius="sm" style={{ textTransform: "none" }}>
                      archived
                    </Badge>
                  ) : null}
                </Table.Td>
                <Table.Td className="tabular">{v?.counts?.f2p ?? "—"}</Table.Td>
                <Table.Td className="tabular">{v?.counts?.p2p ?? "—"}</Table.Td>
                <Table.Td className="tabular">{v?.counts?.flaky ?? "—"}</Table.Td>
                <Table.Td>
                  <Text size="sm">{v?.created_by || "—"}</Text>
                  <Text size="xs" c="dimmed">
                    {relTime(v?.created_at ?? t.created_at)}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Group gap={4} wrap="nowrap" justify="flex-end">
                    <Button size="compact-xs" variant="subtle" onClick={() => onOpen(t.task_id)}>
                      Open
                    </Button>
                    {isAdmin && !t.archived_at ? (
                      <>
                        <Button size="compact-xs" variant="subtle" disabled={busy} onClick={() => onRecapture(t)}>
                          Re-capture
                        </Button>
                        <Button size="compact-xs" variant="subtle" color="red" disabled={busy} onClick={() => onArchive(t.task_id)}>
                          Archive
                        </Button>
                      </>
                    ) : null}
                    {isAdmin && t.archived_at ? (
                      <Button size="compact-xs" variant="subtle" onClick={() => onRestore(t.task_id)}>
                        Restore
                      </Button>
                    ) : null}
                  </Group>
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}

export function TaskDetailView({ detail }: { detail: BenchDetail }) {
  return (
    <Stack gap="lg">
      {detail.versions.map((v) => (
        <Stack key={v.version} gap={6}>
          <Group gap="xs">
            <Title order={4}>v{v.version}</Title>
            <StatusBadge status={v.status} />
            <Text size="xs" c="dimmed">
              {v.created_by ? `by ${v.created_by} · ` : ""}
              {relTime(v.created_at)}
            </Text>
          </Group>
          {v.invalid_reason ? <Text size="sm" c="red">{v.invalid_reason}</Text> : null}
          {v.warnings?.length ? (
            <Text size="sm" c="orange">
              Possible leak in the prompt: {v.warnings.join("; ")}
            </Text>
          ) : null}
          <Text size="sm">
            <Anchor href={v.pr_url} target="_blank" rel="noreferrer">
              PR #{v.pr_number}
            </Anchor>
            {v.issue_number ? ` → issue #${v.issue_number}` : ""}
            {v.base_commit ? (
              <>
                {" "}· base <Code>{v.base_commit.slice(0, 12)}</Code>
              </>
            ) : null}
          </Text>
          {v.counts ? (
            <Text size="sm" className="tabular">
              {v.counts.f2p ?? 0} FAIL_TO_PASS · {v.counts.p2p ?? 0} PASS_TO_PASS · {v.counts.flaky ?? 0} flaky of{" "}
              {v.counts.tests ?? 0} tests
            </Text>
          ) : null}
          {v.artifacts_prefix ? (
            <Text size="sm">
              Artifacts and validation logs: <Code>{v.artifacts_prefix}</Code>
            </Text>
          ) : null}
          {v.interface_notes ? (
            <Text size="sm">
              Interface notes: <Code block>{v.interface_notes}</Code>
            </Text>
          ) : null}
          {v.f2p?.length ? (
            <details>
              <summary>
                <Text span size="sm">
                  FAIL_TO_PASS tests ({v.f2p.length})
                </Text>
              </summary>
              <Code block>{v.f2p.join("\n")}</Code>
            </details>
          ) : null}
        </Stack>
      ))}
    </Stack>
  );
}

// --- Runs ----------------------------------------------------------------------------------------

export function RunsTable({ runs }: { runs: BenchRunList | null }) {
  if (!runs) return <LoadingBlock label="Loading runs…" />;
  if (!runs.items.length) {
    return <EmptyBlock label="No benchmark runs yet. Running tasks × models × efforts arrives in the next phase." />;
  }
  return (
    <Table fz="sm">
      <Table.Thead>
        <Table.Tr>
          <Table.Th>Run</Table.Th>
          <Table.Th>Label</Table.Th>
          <Table.Th>Tasks × variants × trials</Table.Th>
          <Table.Th>Status</Table.Th>
          <Table.Th>Started</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {runs.items.map((r) => (
          <Table.Tr key={r.run_id}>
            <Table.Td>
              <Code>{r.run_id}</Code>
            </Table.Td>
            <Table.Td>{r.label ?? "—"}</Table.Td>
            <Table.Td className="tabular">
              {r.tasks?.length ?? 0} × {r.variants?.length ?? 0} × {r.trials ?? 0}
            </Table.Td>
            <Table.Td>
              <StatusBadge status={r.status} />
            </Table.Td>
            <Table.Td>
              {r.created_by ?? "—"} · {relTime(r.created_at)}
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}

// --- Page ----------------------------------------------------------------------------------------

export function BenchmarksPage() {
  const api = useApi();
  const [tab, setTab] = useState<string | null>("candidates");
  const [list, setList] = useState<BenchList | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  const [runs, setRuns] = useState<BenchRunList | null>(null);
  const [openTask, setOpenTask] = useState<string | null>(null);
  const [detail, setDetail] = useState<BenchDetail | null>(null);
  const [recapture, setRecapture] = useState<CandidateRow[] | null>(null);

  const refresh = useCallback(() => {
    api
      .listBenchmarks({ archived: showArchived })
      .then((l) => {
        setList(l);
        setListError(null);
      })
      .catch((e) => setListError(message(e)));
  }, [api, showArchived]);

  useEffect(refresh, [refresh]);

  // Poll while any capture is in flight, so the status chips move on their own.
  const active = !!list?.items.some((t) => t.latest && ACTIVE_STATUSES.has(t.latest.status));
  useEffect(() => {
    if (!active) return;
    const id = setInterval(refresh, POLL_MS);
    return () => clearInterval(id);
  }, [active, refresh]);

  useEffect(() => {
    if (tab !== "runs") return;
    api.listBenchmarkRuns().then(setRuns).catch((e) => setListError(message(e)));
  }, [api, tab]);

  useEffect(() => {
    if (!openTask) {
      setDetail(null);
      return;
    }
    api.getBenchmark(openTask).then(setDetail).catch((e) => setListError(message(e)));
  }, [api, openTask]);

  const create = async (items: BenchCreateItem[]) => {
    const results = await api.createBenchmarks(items);
    const failed = results.filter((r) => r.status === "invalid");
    notifications.show({
      color: failed.length ? "orange" : "green",
      title: `Started ${results.length - failed.length} of ${results.length} capture${results.length === 1 ? "" : "s"}`,
      message: failed.length ? failed.map((f) => `${f.task_id}: ${f.invalid_reason}`).join("\n") : "Watch the status here.",
    });
    refresh();
  };

  const act = (fn: () => Promise<unknown>, done: string) =>
    fn()
      .then(() => {
        notifications.show({ color: "green", title: done, message: "" });
        refresh();
      })
      .catch((e) => notifications.show({ color: "red", title: "That didn't work", message: message(e) }));

  const isAdmin = !!list?.viewer.is_admin;

  return (
    <Stack gap="sm">
      <Group justify="space-between">
        <Title order={2}>Benchmarks</Title>
        {list && !isAdmin ? (
          <Text size="sm" c="dimmed">
            View only: portal admins make, archive and run benchmarks.
          </Text>
        ) : null}
      </Group>
      {listError ? <ErrorBlock error={listError} /> : null}
      <Tabs value={tab} onChange={setTab} keepMounted={false}>
        <Tabs.List>
          <Tabs.Tab value="candidates">Candidates</Tabs.Tab>
          <Tabs.Tab value="benchmarks">Benchmarks{list ? ` (${list.items.length})` : ""}</Tabs.Tab>
          <Tabs.Tab value="runs">Runs</Tabs.Tab>
        </Tabs.List>
        <Tabs.Panel value="candidates" pt="sm">
          <CandidatesTab list={list} onCreate={create} />
        </Tabs.Panel>
        <Tabs.Panel value="benchmarks" pt="sm">
          <Stack gap="sm">
            <Group justify="space-between">
              <Switch label="Show archived" checked={showArchived} onChange={(e) => setShowArchived(e.currentTarget.checked)} />
              {isAdmin ? (
                <Tooltip label="Running tasks × models × efforts arrives in the next phase">
                  <span>
                    <Button size="xs" disabled>
                      Run…
                    </Button>
                  </span>
                </Tooltip>
              ) : null}
            </Group>
            {!list && !listError ? <LoadingBlock label="Loading benchmarks…" /> : null}
            {list && !list.items.length ? <EmptyBlock label="No benchmarks yet. Pick merged PRs on the Candidates tab." /> : null}
            {list?.items.length ? (
              <BenchmarksTable
                items={list.items}
                isAdmin={isAdmin}
                onOpen={setOpenTask}
                onRecapture={(t) =>
                  setRecapture([
                    {
                      key: `${t.repo}#${t.pr_number}`,
                      repo: t.repo,
                      number: t.pr_number,
                      title: t.latest?.title ?? "",
                      url: t.latest?.pr_url ?? `https://github.com/${t.repo}/pull/${t.pr_number}`,
                      author: null,
                      mergedAt: t.latest?.merged_at ?? null,
                      issue: t.latest?.issue_number ? { repo: t.repo, number: t.latest.issue_number } : null,
                      testFiles: 0,
                      sourceFiles: 0,
                      filesTruncated: false,
                      reason: null,
                    },
                  ])
                }
                onArchive={(id) => act(() => api.archiveBenchmark(id), `Archived ${id}`)}
                onRestore={(id) => act(() => api.restoreBenchmark(id), `Restored ${id}`)}
              />
            ) : null}
          </Stack>
        </Tabs.Panel>
        <Tabs.Panel value="runs" pt="sm">
          <RunsTable runs={runs} />
        </Tabs.Panel>
      </Tabs>
      <Drawer opened={!!openTask} onClose={() => setOpenTask(null)} position="right" size="lg" title={openTask ?? ""}>
        <ScrollArea>{detail ? <TaskDetailView detail={detail} /> : <LoadingBlock />}</ScrollArea>
      </Drawer>
      <MakeBenchmarksDialog opened={!!recapture} rows={recapture ?? []} onClose={() => setRecapture(null)} onSubmit={create} />
    </Stack>
  );
}
