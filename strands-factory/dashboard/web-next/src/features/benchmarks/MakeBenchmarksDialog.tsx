/**
 * "Make benchmarks (N)": one optional interface-notes box per selected PR, then one POST for all.
 * The form is its own component so it renders (and tests) without the Modal's portal.
 */
import { useEffect, useState } from "react";
import { Alert, Button, Group, Modal, Stack, Text, Textarea } from "@mantine/core";
import type { BenchCreateItem } from "../../api/types";
import type { CandidateRow } from "./data";

export const NOTES_MAX = 4000;

export function buildCreateItems(rows: readonly CandidateRow[], notes: Record<string, string>): BenchCreateItem[] {
  return rows.map((r) => {
    const text = (notes[r.key] ?? "").trim();
    return text ? { repo: r.repo, pr_number: r.number, interface_notes: text } : { repo: r.repo, pr_number: r.number };
  });
}

export function notesError(notes: Record<string, string>): string | null {
  const long = Object.entries(notes).find(([, v]) => v.trim().length > NOTES_MAX);
  return long ? `Interface notes for ${long[0]} are longer than ${NOTES_MAX} characters.` : null;
}

export interface MakeBenchmarksFormProps {
  rows: readonly CandidateRow[];
  notes: Record<string, string>;
  onNotes: (key: string, value: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
  submitting: boolean;
  error: string | null;
}

export function MakeBenchmarksForm({ rows, notes, onNotes, onSubmit, onCancel, submitting, error }: MakeBenchmarksFormProps) {
  const invalid = notesError(notes);
  return (
    <Stack gap="sm">
      <Text size="sm" c="dimmed">
        Each PR becomes its own capture: the factory clones it, validates the tests three times in three states, and
        stores a new version. Interface notes are added to the prompt after the issue thread (for example a function
        signature the hidden tests call).
      </Text>
      {rows.map((r) => (
        <Textarea
          key={r.key}
          label={`${r.repo}#${r.number} — ${r.title}`}
          description={r.issue ? `Prompt: issue #${r.issue.number} (whole thread)` : undefined}
          placeholder="Interface notes (optional)"
          autosize
          minRows={2}
          maxRows={8}
          value={notes[r.key] ?? ""}
          onChange={(e) => onNotes(r.key, e.currentTarget.value)}
          error={(notes[r.key] ?? "").trim().length > NOTES_MAX ? `At most ${NOTES_MAX} characters` : undefined}
        />
      ))}
      {error ? <Alert color="red">{error}</Alert> : null}
      <Group justify="flex-end">
        <Button variant="default" onClick={onCancel} disabled={submitting}>
          Cancel
        </Button>
        <Button onClick={onSubmit} loading={submitting} disabled={!rows.length || !!invalid}>
          Make benchmarks ({rows.length})
        </Button>
      </Group>
    </Stack>
  );
}

export function MakeBenchmarksDialog({
  opened,
  rows,
  onClose,
  onSubmit,
}: {
  opened: boolean;
  rows: readonly CandidateRow[];
  onClose: () => void;
  onSubmit: (items: BenchCreateItem[]) => Promise<void>;
}) {
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (opened) {
      setNotes({});
      setError(null);
    }
  }, [opened]);

  const submit = () => {
    setSubmitting(true);
    setError(null);
    onSubmit(buildCreateItems(rows, notes))
      .then(onClose)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setSubmitting(false));
  };

  return (
    <Modal opened={opened} onClose={onClose} title={`Make benchmarks (${rows.length})`} size="lg">
      <MakeBenchmarksForm
        rows={rows}
        notes={notes}
        onNotes={(key, value) => setNotes((n) => ({ ...n, [key]: value }))}
        onSubmit={submit}
        onCancel={onClose}
        submitting={submitting}
        error={error}
      />
    </Modal>
  );
}
