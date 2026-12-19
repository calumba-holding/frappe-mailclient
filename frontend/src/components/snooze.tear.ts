import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { useSnoozeTime } from "./snooze";

type Action = "reopen" | "past" | "wait" | "soon";

const dialog = host({
  open() {
    const clock = new Date(2026, 11, 29, 22, 30);
    const input = useSnoozeTime(() => new Date(clock));
    input.reset();
    return { clock, input, submitted: null as string | null };
  },
  act(app, action: Action) {
    const { clock, input } = app;
    if (action === "reopen") {
      clock.setDate(clock.getDate() + 1);
      input.reset();
    } else if (action === "wait") {
      clock.setHours(clock.getHours() + 2);
    } else {
      input.text.value = action === "past" ? "yesterday" : "in 1 hour";
    }
    app.submitted = input.confirmTime();
  },
  observe: ({ clock, input, submitted }) => ({
    submitted,
    now: clock.getTime(),
    preview: input.parsedDate.value?.getTime() ?? null,
    tomorrow: new Date(clock.getFullYear(), clock.getMonth(), clock.getDate() + 1, 9).getTime(),
  }),
});

export default test<Action, undefined, { dialog: typeof dialog }>({
  id: "snooze-time",
  hosts: { dialog },
  maxSteps: 10,
  choices: () => [choice("reopen"), choice("past"), choice("wait"), choice("soon")],
  act(w, action) { w.hosts.dialog.send(action); },
  reply({ snapshots }, sent) {
    const { submitted, now, preview, tomorrow } = snapshots.dialog;
    if (sent.action === "reopen") expect(preview, "tomorrow-on-reopen").toEqual(tomorrow);
    if (sent.action === "past") expect(submitted, "reject-past-input").toEqual(null);
    if (sent.action === "soon") expect(preview, "relative-hour").toEqual(now + 3_600_000);
    const utc = submitted ? Date.parse(submitted.replace(" ", "T") + "Z") : null;
    if (utc !== null) expect(utc > now, "future-only").toEqual(true);
    expect(utc, "submit-preview").toEqual(preview);
  },
});
