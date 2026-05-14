// Add to end of dashboard.js to fix sync issues

// ===========================================
// STORAGE CHANGE LISTENER (Fix Sync Issues)
// ===========================================

chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;

    console.log('[Dashboard] Storage changed:', Object.keys(changes));

    const activePage = document.querySelector('.page.active');
    if (!activePage) return;

    // Auto-refresh when runtime states change
    if (changes.swarmTabStates) {
        console.log('[Dashboard] Runtime states changed, refreshing...');
        if (activePage.id === 'registryPage') renderRegistry();
        if (activePage.id === 'hubPage') renderHubPage();
        if (activePage.id === 'monitorPage') renderMonitor();
    }

    // Auto-refresh when registry (metadata) changes
    if (changes.swarmRegistry) {
        console.log('[Dashboard] Registry changed, refreshing...');
        if (activePage.id === 'registryPage') renderRegistry();
        if (activePage.id === 'hubPage') renderHubPage();
    }

    // Auto-refresh token status
    if (changes.swarmToken) {
        console.log('[Dashboard] Token changed, refreshing status...');
        checkTokenStatus();
    }
});

console.log('[Dashboard] Storage change listener installed ✅');
