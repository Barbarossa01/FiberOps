#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <libyang/libyang.h>
#include <sysrepo.h>

static volatile int running = 1;

static void sig_handler(int signum) {
    (void)signum;
    running = 0;
}

static int oper_cb(sr_session_ctx_t *session, uint32_t sub_id, const char *module_name,
                   const char *path, const char *request_xpath, uint32_t request_id,
                   struct lyd_node **parent, void *private_data) {
    (void)sub_id; (void)module_name; (void)path; (void)request_xpath; (void)request_id; (void)private_data;
    const struct ly_ctx *ctx = sr_session_acquire_context(session);
    LY_ERR err = lyd_parse_data_path(ctx, "/tmp/operational-state.xml", LYD_XML, LYD_PARSE_ONLY, 0, parent);
    sr_session_release_context(session);
    return (err == LY_SUCCESS) ? SR_ERR_OK : SR_ERR_OPERATION_FAILED;
}

int main(void) {
    sr_conn_ctx_t *conn = NULL;
    sr_session_ctx_t *sess = NULL;
    sr_subscription_ctx_t *sub = NULL;

    signal(SIGINT, sig_handler);
    signal(SIGTERM, sig_handler);

    if (sr_connect(0, &conn) != SR_ERR_OK) return 1;
    if (sr_session_start(conn, SR_DS_OPERATIONAL, &sess) != SR_ERR_OK) return 1;
    if (sr_oper_get_subscribe(sess, "pon-olt", "/pon-olt:olt", oper_cb, NULL, 0, &sub) != SR_ERR_OK) return 1;

    printf("[oper_provider] Serving /pon-olt:olt operational state...\n");
    fflush(stdout);

    while (running) {
        sleep(1);
    }

    sr_unsubscribe(sub);
    sr_session_stop(sess);
    sr_disconnect(conn);
    return 0;
}