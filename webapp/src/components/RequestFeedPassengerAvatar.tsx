import { useState } from "react";
import { SmallAvatar } from "./adminUi";

// The feed keys this component by URL, so a previous photo's error cannot hide its replacement.
export function RequestFeedPassengerAvatar({ src, name }: { src?: string; name: string }) {
  const [failed, setFailed] = useState(false);
  return <SmallAvatar src={failed ? undefined : src} name={name} size={46} onError={() => setFailed(true)} />;
}
