/**
 * Permission-gated Frappe Socket.IO multiplayer handler for Mailclient.
 * Modeled on frappe/helpdesk/realtime/handlers.js with race-safe join sequence tracking.
 */

function threadRoom(threadId) {
  return "mailclient_thread:" + threadId;
}

function accountRoom(accountName) {
  return "mailclient_account:" + accountName;
}

function listRoomUsers(socket, room) {
  const clientIds = Array.from(socket.nsp.adapter.rooms.get(room) || []);
  const users = new Set();
  socket.nsp.sockets.forEach((sock) => {
    if (clientIds.includes(sock.id) && sock.user) {
      users.add(sock.user);
    }
  });
  return Array.from(users);
}

function broadcastPresence(socket, threadId) {
  const room = threadRoom(threadId);
  const users = listRoomUsers(socket, room);
  socket.nsp.to(room).emit("mailclient:presence", {
    thread_id: threadId,
    viewers: users,
    total_viewers: users.length,
  });
}

function parseAllowedResponse(res) {
  if (!res) return Promise.resolve(false);
  if (typeof res.json === "function") {
    return res
      .json()
      .then((body) => Boolean(body && body.message && body.message.ok && body.message.data && body.message.data.allowed))
      .catch(() => false);
  }
  const inner = res.message || res;
  return Promise.resolve(Boolean(inner && inner.ok && inner.data && inner.data.allowed));
}

function mailclientHandlers(socket) {
  const activeThreads = new Map();
  const activeAccounts = new Map();
  let joinSeq = 0;

  socket.on("mailclient:join_account", (emailAccount, acknowledge) => {
    if (!emailAccount || typeof emailAccount !== "string") return;
    const seq = ++joinSeq;
    activeAccounts.set(emailAccount, seq);
    socket.frappe_request(
      "/api/method/mailclient.mail.http.routes.check_realtime_permission",
      { email_account: emailAccount }
    )
      .then((res) => parseAllowedResponse(res))
      .then(async (allowed) => {
        if (!allowed || activeAccounts.get(emailAccount) !== seq) return false;
        await socket.join(accountRoom(emailAccount));
        return true;
      })
      .catch(() => false)
      .then((joined) => typeof acknowledge === "function" && acknowledge(joined));
  });

  socket.on("mailclient:leave_account", (emailAccount) => {
    if (!activeAccounts.delete(emailAccount)) return;
    socket.leave(accountRoom(emailAccount));
  });

  socket.on("mailclient:join_thread", (threadId) => {
    if (!threadId || typeof threadId !== "string") return;
    const seq = ++joinSeq;
    activeThreads.set(threadId, seq);

    socket.frappe_request(
      "/api/method/mailclient.mail.http.routes.check_realtime_permission",
      { thread_id: threadId }
    )
      .then((res) => parseAllowedResponse(res))
      .then((allowed) => {
        if (activeThreads.get(threadId) !== seq) return false;
        if (!allowed) return false;
        socket.join(threadRoom(threadId));
        broadcastPresence(socket, threadId);
        return true;
      })
      .catch(() => false);
  });

  socket.on("mailclient:leave_thread", (threadId) => {
    if (!threadId || typeof threadId !== "string") return;
    activeThreads.delete(threadId);
    socket.leave(threadRoom(threadId));
    broadcastPresence(socket, threadId);
  });

  socket.on("mailclient:typing_start", (threadId) => {
    if (!threadId || !socket.rooms.has(threadRoom(threadId))) return;
    socket.to(threadRoom(threadId)).emit("mailclient:typing", {
      thread_id: threadId,
      user: socket.user,
      typing: true,
    });
  });

  socket.on("mailclient:typing_stop", (threadId) => {
    if (!threadId || !socket.rooms.has(threadRoom(threadId))) return;
    socket.to(threadRoom(threadId)).emit("mailclient:typing", {
      thread_id: threadId,
      user: socket.user,
      typing: false,
    });
  });

  socket.on("disconnect", () => {
    for (const threadId of activeThreads.keys()) {
      broadcastPresence(socket, threadId);
    }
    activeAccounts.clear();
    activeThreads.clear();
  });
}

module.exports = mailclientHandlers;
