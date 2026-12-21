type RouteOwner = { generation: string; userId: number };
type RouteNames = { from: string; to: string };

let pending: { marker: string; owner: RouteOwner; route: RouteNames } | undefined;

export const repeatRequestRoute = {
  stage(owner: RouteOwner, from: string, to: string): string {
    const marker = crypto.randomUUID();
    pending = { marker, owner, route: { from, to } };
    return marker;
  },
  consume(marker: string, owner: RouteOwner): RouteNames | undefined {
    if (pending?.marker !== marker) return;
    const entry = pending;
    pending = undefined;
    if (entry.owner.userId === owner.userId && entry.owner.generation === owner.generation) return entry.route;
  },
};
