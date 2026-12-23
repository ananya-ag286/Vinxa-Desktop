import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ConsentDialog } from "./ConsentDialog";

const details = { micName: "Headset Mic", systemName: "Headphones", language: "hinglish" as const, sttProvider: "Gnani AI", notesProvider: "Gnani AI (Evon)" };

describe("ConsentDialog", () => {
  it("keeps Start disabled until consent is ticked, then confirms", async () => {
    const onConfirm = vi.fn();
    render(<ConsentDialog open details={details} busy={false} error={null} onCancel={() => undefined} onConfirm={onConfirm} />);
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(start).toBeDisabled();
    await userEvent.click(start);
    expect(onConfirm).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("checkbox"));
    expect(start).toBeEnabled();
    await userEvent.click(start);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("focuses Cancel first and closes on Escape without starting", async () => {
    const onCancel = vi.fn();
    const onConfirm = vi.fn();
    render(<ConsentDialog open details={details} busy={false} error={null} onCancel={onCancel} onConfirm={onConfirm} />);
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("discloses devices, cloud providers and language", () => {
    render(<ConsentDialog open details={details} busy={false} error={null} onCancel={() => undefined} onConfirm={() => undefined} />);
    expect(screen.getByText("Headset Mic")).toBeInTheDocument();
    expect(screen.getByText("Headphones")).toBeInTheDocument();
    expect(screen.getByText("Gnani AI")).toBeInTheDocument();
    expect(screen.getByText("Gnani AI (Evon)")).toBeInTheDocument();
    expect(screen.getByText(/Hinglish transcription/)).toBeInTheDocument();
  });

  it("asks again every time it opens", async () => {
    const props = { details, busy: false, error: null, onCancel: () => undefined, onConfirm: () => undefined };
    const { rerender } = render(<ConsentDialog open {...props} />);
    await userEvent.click(screen.getByRole("checkbox"));
    rerender(<ConsentDialog open={false} {...props} />);
    rerender(<ConsentDialog open {...props} />);
    expect(screen.getByRole("checkbox")).not.toBeChecked();
  });
});

describe("ConsentDialog speaker option", () => {
  it("is hidden unless offered, and confirm reports whether it was ticked", async () => {
    const onConfirm = vi.fn();
    const { rerender } = render(<ConsentDialog open details={details} busy={false} error={null} onCancel={() => undefined} onConfirm={onConfirm} />);
    expect(screen.queryByTestId("speaker-consent")).toBeNull();
    rerender(<ConsentDialog open details={{ ...details, speakerOffered: true }} busy={false} error={null} onCancel={() => undefined} onConfirm={onConfirm} />);
    const spk = screen.getByRole("checkbox", { name: /tell remote speakers apart/i });
    expect(spk).not.toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: /I have told everyone/ }));
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    expect(onConfirm).toHaveBeenLastCalledWith(false);
    await userEvent.click(spk);
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    expect(onConfirm).toHaveBeenLastCalledWith(true);
  });
});