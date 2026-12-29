// A list of work with what needs the person first, that does not move under them (#1013, #1019).
import { useMemo, useState } from "react";

/**
 * ``rows`` in the order ``sort`` gives, kept from then on: a save changes a row's state, not its
 * place. The order is worked out again when a row starts to need the person (a run ended). A row
 * that came since goes last. ``id`` and ``needs`` tell a row's id and whether it needs the person;
 * with an ``id`` that stays the same function, equal rows give the same array.
 */
export function useSteadyOrder<T>(rows: T[], id: (row: T) => string, needs: (row: T) => boolean, sort: (rows: T[]) => T[]): T[] {
  const now: ReadonlySet<string> = new Set(rows.filter(needs).map(id));
  const [order, setOrder] = useState(() => ({ ids: sort(rows).map(id), needed: now }));
  if ([...now].some((one) => !order.needed.has(one))) setOrder({ ids: sort(rows).map(id), needed: now });
  else if (now.size < order.needed.size) setOrder({ ids: order.ids, needed: now }); // checked: it may need them again later
  const { ids } = order;
  return useMemo(() => {
    const place = new Map(ids.map((one, i) => [one, i]));
    const at = (row: T) => place.get(id(row)) ?? ids.length;
    return [...rows].sort((x, y) => at(x) - at(y));
  }, [rows, ids, id]);
}
