import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { useSteadyOrder } from "./steadyOrder";

type Row = { id: string; needs: boolean };
const id = (r: Row) => r.id;
const needs = (r: Row) => r.needs;
const needsFirst = (rows: Row[]) => [...rows].sort((a, b) => Number(b.needs) - Number(a.needs));
const rowsOf = (text: string): Row[] => text.split(" ").map((one) => ({ id: one[0], needs: one.endsWith("!") }));

it("gives the new order in the very render that brings new rows, and keeps places through a save", () => {
  const seen: string[] = []; // every pass, also those React draws again before anything shows
  function List({ rows }: { rows: Row[] }) {
    seen.push(useSteadyOrder(rows, id, needs, needsFirst).map(id).join(""));
    return null;
  }
  const { rerender } = render(<List rows={[]} />);
  const pass = (text: string) => {
    seen.length = 0;
    rerender(<List rows={rowsOf(text)} />);
    return [...new Set(seen)];
  };
  expect(pass("a b! c!")).toEqual(["bca"]); // loaded
  expect(pass("a b c!")).toEqual(["bca"]); // b was checked: it keeps its place
  expect(pass("a! b c!")).toEqual(["acb"]); // a run left a for the person
});
