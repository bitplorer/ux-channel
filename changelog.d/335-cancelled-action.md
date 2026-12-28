- **Security:** an action that is cancelled while it runs, by a timeout of the app or a shutdown, leaves an entry in the
  audit log. The after-hooks run once with a failed Result, error code `cancelled`, and then the caller gets the cancel
  as before. Before, they did not run, although part of the work may have been done. An after-hook that undoes or counts
  failures now sees these too.
