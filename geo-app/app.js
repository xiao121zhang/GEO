pageViews.set(0, { html: dashboard });
pageViews.set(1, { html: wordsPage, mounted: qRefresh });
pageViews.set(2, { html: collectionPage, mounted: mountCollectionPage });
pageViews.set(3, { html: analysisPage, mounted: restoreRuleSelection });
pageViews.set(4, { html: scriptsPage });
pageViews.set(5, { html: renderScriptDiagnosisPage });
pageViews.set(6, { html: renderVideoDiagnosisPage, mounted: setupVideoPlayer });

window.addEventListener('pagehide', saveWorkspaceSession);
restoreWorkspaceSession();
bootstrapFromServer();
