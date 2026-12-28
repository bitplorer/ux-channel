- **Security:** a WebSocket message is read by the same rules as an HTTP body: at most 32 levels deep, no `NaN` and no
  number over 64 bits. One that breaks them is refused with an error, and the socket stays open.
