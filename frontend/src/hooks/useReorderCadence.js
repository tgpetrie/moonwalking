import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

const EMPTY_ROWS = [];
const useCommitEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

export function useReorderCadence(rows, sortFn, ms, getRowIdentity, frozen = false, memoryRef) {
  const currentRows = Array.isArray(rows) ? rows : EMPTY_ROWS;
  const latestRowsRef = useRef(currentRows);
  const timerRef = useRef(null);
  const prevLenRef = useRef(currentRows.length);
  // memoryRef outlives a table that unmounts (workspace switch) while frozen.
  const restored = frozen ? memoryRef?.current : null;
  const lastDisplayedRowsRef = useRef(restored?.rows ?? new Map());
  const wasFrozenRef = useRef(frozen);
  const [displayOrder, setDisplayOrder] = useState(() =>
    restored?.order ?? [...currentRows].sort(sortFn).map(getRowIdentity).filter(Boolean)
  );

  const rowsById = useMemo(() => {
    const map = new Map();
    for (const row of currentRows) {
      const id = getRowIdentity(row);
      if (id && !map.has(id)) map.set(id, row);
    }
    return map;
  }, [currentRows, getRowIdentity]);

  const displayedRows = useMemo(() => {
    const previousRows = frozen ? lastDisplayedRowsRef.current : null;
    return displayOrder.map((id) => rowsById.get(id) ?? previousRows?.get(id)).filter(Boolean);
  }, [displayOrder, rowsById, frozen]);

  useCommitEffect(() => {
    lastDisplayedRowsRef.current = new Map(displayedRows.map((row) => [getRowIdentity(row), row]));
    if (memoryRef) memoryRef.current = { order: displayOrder, rows: lastDisplayedRowsRef.current };
  }, [displayedRows, displayOrder, getRowIdentity, memoryRef]);

  useCommitEffect(() => {
    latestRowsRef.current = currentRows;
    const thawed = wasFrozenRef.current && !frozen;
    wasFrozenRef.current = frozen;
    // Commit at once on a row count change, and on thaw: the held ids may be gone.
    const immediate = thawed || currentRows.length !== prevLenRef.current;

    if (frozen || immediate) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const commit = () => {
      const sorted = [...latestRowsRef.current].sort(sortFn);
      setDisplayOrder(sorted.map(getRowIdentity).filter(Boolean));
    };

    if (frozen) {
      // Nothing on screen yet (first data arrived already stale): show it, then hold.
      if (!displayedRows.length && rowsById.size) {
        prevLenRef.current = currentRows.length;
        commit();
      }
      return;
    }

    if (immediate) {
      prevLenRef.current = currentRows.length;
      commit();
      return;
    }

    if (timerRef.current !== null) return;
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      commit();
    }, ms);
  }, [currentRows, rowsById, displayedRows, sortFn, ms, getRowIdentity, frozen]);

  useCommitEffect(() => () => {
    clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  return displayedRows;
}
