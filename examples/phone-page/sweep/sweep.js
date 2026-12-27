// Deletes what the mailbox of ftask.dev/api/phone/<token> (functions/api/phone/[token].js) holds past its time, every five minutes:
// a phone's alert address that no board fetched, and the hour's counts of tries. The site's own functions cannot run by the clock.
// No address of its own (workers_dev = false, no route): it only ever runs on its schedule.
export default {
  async scheduled(controller, env, ctx) {
    const now = Math.floor(Date.now() / 1000);
    await env.PAIR.batch([
      env.PAIR.prepare("DELETE FROM phone WHERE until <= ?").bind(now),
      env.PAIR.prepare("DELETE FROM phone_rate WHERE until <= ?").bind(now),
    ]);
  },
};
