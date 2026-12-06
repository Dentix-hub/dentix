export function useRegisterSW() {
    return {
        needRefresh: [false, () => {}],
        offlineReady: [false, () => {}],
        updateServiceWorker: async () => {},
    };
}

export function registerSW() {
    return async () => {};
}
