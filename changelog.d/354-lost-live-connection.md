- A page that was open for longer than its push ticket (5 minutes) gets live updates again after a lost
  connection, over SSE and WebSocket. The client loads the page in the background, takes the new ticket and Caps
  from it, paints the live regions so that nothing missed stays old, and then connects. Typed text stays.
- When the visitor has signed out or in as somebody else, the live updates end and a message in the page asks for a
  reload. An expired Cap is not renewed from a page of another sign-in either.
- `ch.body_attrs(push_topic=…)` writes `data-channel-push-regions` with the regions that `ch.live.bind` bound to
  the topics.
