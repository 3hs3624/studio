# Load balancer for compose.ha.yaml (ADR-048).
# Every web replica behind the service name "web" is found by DNS; a replica leaves the pool while its
# /readyz fails (draining, starting, pending migration) and a refused connection is retried on another one.
http://{$APP_HOST:localhost} {
    redir https://{$APP_HOST:localhost}:{$EXTERNAL_HTTPS_PORT:8443}{uri} permanent
}

{$APP_HOST:localhost} {
    handle_path /static/* {
        root * /srv/static
        file_server
    }
    handle {
        reverse_proxy {
            dynamic a web 8000 {
                refresh 5s
            }
            lb_policy round_robin
            lb_try_duration 10s
            lb_try_interval 250ms
            fail_duration 10s
            health_uri /readyz
            health_interval 2s
            health_timeout 3s
            health_headers {
                Host {$APP_HOST:localhost}
                X-Forwarded-Proto https
            }
            header_up X-Forwarded-Proto {scheme}
        }
    }
}
