- **Breaking:** `POST /ux-channel/batch` takes its list only as `intents`. The second name, `batch`, is gone; the answer
  still has the Results in `batch`. A body without `intents` is a `bad_request` that says so. Before, it was an empty
  success.
