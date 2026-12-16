import { useEffect, useState } from "react";

export function useDetourCapExpired(deadline: number | undefined): boolean {
  const [expiredAt, setExpiredAt] = useState<number>();
  useEffect(() => {
    if (deadline === undefined) return;
    let timer: ReturnType<typeof setTimeout>;
    const check = () => {
      const remaining = deadline - Date.now();
      if (remaining <= 0) setExpiredAt(deadline);
      else timer = setTimeout(check, Math.min(remaining, 2_147_483_647));
    };
    check();
    return () => clearTimeout(timer);
  }, [deadline]);
  return deadline !== undefined && (expiredAt === deadline || Date.now() >= deadline);
}
