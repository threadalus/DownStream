import { useEffect, useState } from 'react';

export function useReleaseClock(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setNow(Date.now());
    }, 60_000 - (Date.now() % 60_000));
    return () => {
      window.clearTimeout(timer);
    };
  }, [now]);
  return now;
}
