import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

const EMPTY_ROWS = [];
const useCommitEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

export function useReorderCadence(rows, sortFn, ms, getRowIdentity, frozen = false) {
  const currentRows = Array.isArray(rows) ? rows : EMPTY_ROWS;
  const latestRowsRef = useRef(currentRows);
  const timerRef = useRef(null);
  const prevLenRef = useRef(currentRows.length);
  const lastDisplayedRowsRef = useRef(new Map());
  const [displayOrder, setDisplayOrder] = useState(() =>
    [...currentRows].sort(sortFn).map(getRowIdentity).filter(Boolean)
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
  }, [displayedRows, getRowIdentity]);

  useCommitEffect(() => {
    latestRowsRef.current = currentRows;

    if (frozen || currentRows.length !== prevLenRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (frozen) return;

    const commit = () => {
      const sorted = [...latestRowsRef.current].sort(sortFn);
      setDisplayOrder(sorted.map(getRowIdentity).filter(Boolean));
    };

    // Preserve the immediate commit on a row count change.
    if (currentRows.length !== prevLenRef.current) {
      prevLenRef.current = currentRows.length;
      commit();
      return;
    }

    if (timerRef.current !== null) return;
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      commit();
    }, ms);
  }, [currentRows, sortFn, ms, getRowIdentity, frozen]);

  useCommitEffect(() => () => {
    clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  return displayedRows;
}
