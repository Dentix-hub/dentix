/**
 * Canonical inventory query keys.
 * Every producer and consumer must use these identities so an invalidation
 * after a mutation actually reaches the mounted list/modal queries.
 */
export const inventoryKeys = {
    all: ['inventory'],

    stockRoot: () => [...inventoryKeys.all, 'stock'],
    stock: (filters = {}) => [...inventoryKeys.stockRoot(), filters],
    stockSummary: ['inventory', 'stock-summary'],
    stockCheck: (materials) => [...inventoryKeys.all, 'stock-check', materials],

    materials: ['inventory', 'materials'],
    materialStock: (materialId) => [...inventoryKeys.all, 'material-stock', materialId],
    categories: ['inventory', 'categories'],

    warehouses: ['inventory', 'warehouses'],
    activeSessions: ['inventory', 'active-sessions'],
    procedureWeights: (materialId) => [...inventoryKeys.all, 'procedure-weights', materialId],
};

export default inventoryKeys;
