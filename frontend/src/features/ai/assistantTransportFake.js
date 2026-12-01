/**
 * T030 test helper: a transport-level fake for the shared axios client.
 *
 * It deliberately sits below the apiClient interceptors, so tests exercise the
 * real endpoint URLs, request bodies, response-envelope unwrapping and
 * unwrap-vs-skipUnwrap behavior instead of replacing the API layer with mocks.
 */
import { api } from '@/api/apiClient';

export function envelope(data, message = '') {
    return { success: true, data, message };
}

export function createAssistantTransportFake() {
    const calls = [];
    const routes = [];
    const deferred = new Map();
    let previousAdapter = null;

    const adapter = async (config) => {
        const url = config.url || '';
        const method = (config.method || 'get').toUpperCase();
        let body = null;
        if (config.data != null) {
            try {
                body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
            } catch {
                body = config.data;
            }
        }
        const call = { url, method, body, params: config.params, headers: config.headers };
        calls.push(call);
        const route = routes.find((item) => item.method === method && item.match(url, call));
        if (!route) {
            const error = new Error(`Unexpected transport call: ${method} ${url}`);
            error.config = config;
            error.response = { status: 404, data: { success: false, detail: 'unsupported test route' } };
            throw error;
        }
        const result = route.handle(call);
        if (result?.defer) {
            return new Promise((resolve, reject) => {
                deferred.set(result.key, {
                    resolve: (response) => resolve({
                        data: response.payload ?? envelope(response.data, response.message),
                        status: response.status || 200,
                        statusText: 'OK',
                        headers: {},
                        config,
                    }),
                    reject: (response) => {
                        const error = new Error('Deferred transport rejection');
                        error.config = config;
                        if (response?.networkError) {
                            reject(error);
                            return;
                        }
                        error.response = {
                            status: response.status,
                            data: {
                                success: false,
                                detail: response.detail || 'request failed',
                                ...(response.data !== undefined ? { data: response.data } : {}),
                            },
                        };
                        reject(error);
                    },
                });
            });
        }
        if (result?.status >= 400) {
            const error = new Error(`Transport rejection: ${method} ${url}`);
            error.config = config;
            error.response = {
                status: result.status,
                data: {
                    success: false,
                    detail: result.detail || 'request failed',
                    ...(result.data !== undefined ? { data: result.data } : {}),
                },
            };
            throw error;
        }
        return {
            data: result?.payload ?? envelope(result?.data, result?.message),
            status: result?.status || 200,
            statusText: 'OK',
            headers: {},
            config,
        };
    };

    return {
        calls,
        route(method, match, handle) {
            routes.push({ method, match, handle });
        },
        install() {
            previousAdapter = api.defaults.adapter;
            api.defaults.adapter = adapter;
        },
        restore() {
            api.defaults.adapter = previousAdapter;
        },
        defer(key) {
            return { defer: true, key };
        },
        settle(key, response) {
            const pending = deferred.get(key);
            if (!pending) throw new Error(`No deferred transport call for ${key}`);
            deferred.delete(key);
            if (response?.networkError || response?.status >= 400) pending.reject(response);
            else pending.resolve(response || { data: null });
        },
        callsFor(urlFragment, method) {
            return calls.filter((call) => call.url.includes(urlFragment)
                && (!method || call.method === method));
        },
    };
}
