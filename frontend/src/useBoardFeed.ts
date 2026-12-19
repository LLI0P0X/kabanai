import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { subscribeFeed } from "./feed";

// The feed's whole job (docs/08 "Live updates": card views, board badges and
// lease countdowns "update without polling"): every frame invalidates the
// board query, the page re-reads the projection, and the badges, the lease
// indicator and the escalated view render what the read now says. The feed
// holds no board state of its own — the read is the truth, the events are
// only the signal to re-read it (KBN-82's recorded reading).
//
// The query key is the board's own (`["cards", project]`, the key `Board`
// queries under); the coupling is deliberate — the feed exists to invalidate
// that one query, and a key the hook invented would invalidate nothing.
export function useBoardFeed(ref: string, token: string): void {
  const client = useQueryClient();
  useEffect(() => {
    return subscribeFeed({
      ref,
      token,
      onEvent: () => {
        void client.invalidateQueries({ queryKey: ["cards", ref] });
      },
    });
  }, [ref, token, client]);
}