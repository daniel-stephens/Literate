import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import Tabs, { TabPanel } from "./Tabs";

const TABS = [
  { id: "protocol", label: "Protocol" },
  { id: "directions", label: "Directions" },
  { id: "sources", label: "Sources", count: 3 },
];

function Page() {
  const [tab, setTab] = useState("protocol");
  return (
    <>
      <Tabs label="Scoping" prefix="scoping" tabs={TABS} selected={tab} onSelect={setTab} />
      {TABS.map((t) => (
        <TabPanel key={t.id} prefix="scoping" id={t.id} selected={tab}>
          <input aria-label={`Field in ${t.label}`} />
        </TabPanel>
      ))}
    </>
  );
}

describe("Tabs (H14-1d)", () => {
  it("names the row, marks the selected tab and ties each tab to its panel", () => {
    render(<Page />);
    expect(screen.getByRole("tablist", { name: "Scoping" })).toBeInTheDocument();
    const protocol = screen.getByRole("tab", { name: "Protocol" });
    expect(protocol).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Directions" })).toHaveAttribute("aria-selected", "false");
    const panel = screen.getByRole("tabpanel", { name: "Protocol" });
    expect(protocol).toHaveAttribute("aria-controls", panel.id);
    expect(screen.getByRole("tab", { name: "Sources 3" })).toHaveTextContent("Sources 3");
  });

  it("shows the selected tab's panel and keeps the others drawn but hidden, with what was typed", async () => {
    render(<Page />);
    await userEvent.type(screen.getByLabelText("Field in Protocol"), "half a thought");
    await userEvent.click(screen.getByRole("tab", { name: "Directions" }));
    expect(screen.getByRole("tabpanel", { name: "Directions" })).toBeVisible();
    expect(screen.queryByRole("tabpanel", { name: "Protocol" })).not.toBeInTheDocument(); // hidden from roles
    await userEvent.click(screen.getByRole("tab", { name: "Protocol" }));
    expect(screen.getByLabelText("Field in Protocol")).toHaveValue("half a thought");
  });

  it("moves with the arrow keys, Home and End, selecting as it goes, and wraps at the ends", async () => {
    render(<Page />);
    screen.getByRole("tab", { name: "Protocol" }).focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Directions" })).toHaveFocus();
    expect(screen.getByRole("tab", { name: "Directions" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{End}");
    expect(screen.getByRole("tab", { name: "Sources 3" })).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Protocol" })).toHaveFocus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: "Sources 3" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Home}");
    expect(screen.getByRole("tab", { name: "Protocol" })).toHaveAttribute("aria-selected", "true");
  });

  it("leaves the browser's own keys alone: Alt or Cmd with an arrow does not change the tab", async () => {
    render(<Page />);
    screen.getByRole("tab", { name: "Protocol" }).focus();
    await userEvent.keyboard("{Alt>}{ArrowRight}{/Alt}");
    await userEvent.keyboard("{Meta>}{ArrowRight}{/Meta}");
    expect(screen.getByRole("tab", { name: "Protocol" })).toHaveAttribute("aria-selected", "true");
  });

  it("has one tab stop: Tab leaves the row for the selected panel", async () => {
    render(<Page />);
    await userEvent.click(screen.getByRole("tab", { name: "Directions" }));
    expect(screen.getByRole("tab", { name: "Protocol" })).toHaveAttribute("tabindex", "-1");
    expect(screen.getByRole("tab", { name: "Directions" })).toHaveAttribute("tabindex", "0");
    await userEvent.tab();
    expect(screen.getByLabelText("Field in Directions")).toHaveFocus();
  });
});
