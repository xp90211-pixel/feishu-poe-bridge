// Classify offline evidence without treating an omitted option as a proven bug.
export function classifyAttachSupport({version, attachForwardsFlag, launchForwardsFlag, extensionOption}) {
  if (version !== '1.9.0' || typeof attachForwardsFlag !== 'boolean' || launchForwardsFlag !== true
      || typeof extensionOption?.describe !== 'string') {
    return {code: 'ATTACH_PREFLIGHT_SOURCE_OR_PACKAGE_UNRECOGNIZED', recognized: false};
  }
  const pipeOnlyNote = extensionOption.describe.includes('only supported with a pipe connection');
  const configuredConflicts = Array.isArray(extensionOption.conflicts) ? extensionOption.conflicts : [];
  return {
    code: !attachForwardsFlag && pipeOnlyNote
      ? 'ATTACH_EXTENSION_WORKFLOW_UNSUPPORTED'
      : 'ATTACH_REQUIRES_SEPARATE_LIVE_VERIFICATION',
    recognized: true,
    documented_pipe_only_note: pipeOnlyNote,
    cli_declares_attach_conflict: ['autoConnect', 'browserUrl', 'wsEndpoint'].some(x => configuredConflicts.includes(x)),
    attach_forwards_extension_flag: attachForwardsFlag,
    upstream_bug_proven: false,
    next: !attachForwardsFlag && pipeOnlyNote
      ? 'Use the supported launched-browser mode for extension diagnostics. Keep authenticated business browsing in the ordinary Chrome session. Do not patch target filters or retry login challenges.'
      : 'Offline evidence cannot establish live extension support. Check official support and verify separately before enabling this workflow.',
  };
}
