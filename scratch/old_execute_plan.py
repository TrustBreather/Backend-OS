
> scratch\old_app.py:5862:def execute_plan(req: PlanExecuteRequest, request: Request):
  scratch\old_app.py:5863:    """Execute a plan of multiple steps sequentially."""
  scratch\old_app.py:5864:    try:
  scratch\old_app.py:5865:        meta = load_job_meta(req.job_id)
  scratch\old_app.py:5866:        policy = meta["policy"]
  scratch\old_app.py:5867:        workspace_path = meta["workspace_path"]
  scratch\old_app.py:5868:        
  scratch\old_app.py:5869:        append_event(req.job_id, {
  scratch\old_app.py:5870:            "level": "info",
  scratch\old_app.py:5871:            "type": "plan_started",
  scratch\old_app.py:5872:            "step_count": len(req.plan),
  scratch\old_app.py:5873:            "fail_fast": req.fail_fast
  scratch\old_app.py:5874:        })
  scratch\old_app.py:5875:        
  scratch\old_app.py:5876:        results = []
  scratch\old_app.py:5877:        all_artifacts = []
  scratch\old_app.py:5878:        all_changed = ChangedInfo()
  scratch\old_app.py:5879:        
  scratch\old_app.py:5880:        for step in req.plan:
  scratch\old_app.py:5881:            # Determine cwd for this step
  scratch\old_app.py:5882:            step_cwd = step.cwd or workspace_path
  scratch\old_app.py:5883:            if step_cwd:
  scratch\old_app.py:5884:                step_cwd = str(resolve_job_path(req.job_id, step_cwd))
  scratch\old_app.py:5885:                validate_path_security(req.job_id, step_cwd)
  scratch\old_app.py:5886:            
  scratch\old_app.py:5887:            append_event(req.job_id, {
  scratch\old_app.py:5888:                "level": "info",
  scratch\old_app.py:5889:                "type": "plan_step_start",
  scratch\old_app.py:5890:                "step_id": step.id,
  scratch\old_app.py:5891:                "step_type": step.type
  scratch\old_app.py:5892:            })
  scratch\old_app.py:5893:            
  scratch\old_app.py:5894:            step_result = None
  scratch\old_app.py:5895:            
  scratch\old_app.py:5896:            # Execute step based on type
  scratch\old_app.py:5897:            if step.type == "run_command":
  scratch\old_app.py:5898:                if not step.command:
  scratch\old_app.py:5899:                    step_result = PlanStepResult(
  scratch\old_app.py:5900:                        id=step.id,
  scratch\old_app.py:5901:                        status="FAILED",
  scratch\old_app.py:5902:                        summary="Missing 'command' field for run_command step",
  scratch\old_app.py:5903:                        error_code="MISSING_FIELD"
  scratch\old_app.py:5904:                    )
  scratch\old_app.py:5905:                else:
  scratch\old_app.py:5906:                    # Check network policy
  scratch\old_app.py:5907:                    try:
  scratch\old_app.py:5908:                        check_network_allowed(req.job_id, step.command)
  scratch\old_app.py:5909:                    except HTTPException as e:
  scratch\old_app.py:5910:                        step_result = PlanStepResult(
  scratch\old_app.py:5911:                            id=step.id,
  scratch\old_app.py:5912:                            status="FAILED",
  scratch\old_app.py:5913:                            summary=e.detail,
  scratch\old_app.py:5914:                            error_code="PERMISSION_DENIED",
  scratch\old_app.py:5915:                            suggested_next="ask_user"
  scratch\old_app.py:5916:                        )
  scratch\old_app.py:5917:                        results.append(step_result)
  scratch\old_app.py:5918:                        if req.fail_fast:
  scratch\old_app.py:5919:                            return PlanExecuteResponse(
  scratch\old_app.py:5920:                                status="FAILED",
  scratch\old_app.py:5921:                                job_id=req.job_id,
  scratch\old_app.py:5922:                                summary=f"Plan execution stopped at step '{step.id}': 
{e.detail}",
  scratch\old_app.py:5923:                                failed_step_id=step.id,
  scratch\old_app.py:5924:                                steps=results,
  scratch\old_app.py:5925:                                artifacts=all_artifacts,
  scratch\old_app.py:5926:                                changed=all_changed
  scratch\old_app.py:5927:                            )
  scratch\old_app.py:5928:                        continue
  scratch\old_app.py:5929:                    
  scratch\old_app.py:5930:                    # Delegate gating/retries/logging to run_command (supports 
approval_token)
  scratch\old_app.py:5931:                    # Fix: Ensure max_retries is never negative (default to 1 attempt if 
max_attempts missing)
  scratch\old_app.py:5932:                    max_attempts = (step.retry or {}).get("max_attempts", 1)
  scratch\old_app.py:5933:                    max_retries = max(0, int(max_attempts) - 1)
  scratch\old_app.py:5934:                    cmd_req = RunCommandRequest(
  scratch\old_app.py:5935:                        job_id=req.job_id,
  scratch\old_app.py:5936:                        shell=step.shell or "powershell",
  scratch\old_app.py:5937:                            cwd=step_cwd,
  scratch\old_app.py:5938:                            command=step.command,
  scratch\old_app.py:5939:                            timeout_sec=step.timeout_sec,
  scratch\old_app.py:5940:                            capture=req.capture,
  scratch\old_app.py:5941:                        approval_token=step.approval_token,
  scratch\old_app.py:5942:                        max_retries=max_retries,
  scratch\old_app.py:5943:                            retry_backoff_ms=500
  scratch\old_app.py:5944:                        )
  scratch\old_app.py:5945:                    cmd_result = run_command(cmd_req, request)
  scratch\old_app.py:5946:                    
  scratch\old_app.py:5947:                    step_result = PlanStepResult(
  scratch\old_app.py:5948:                            id=step.id,
  scratch\old_app.py:5949:                            status=cmd_result.status,
  scratch\old_app.py:5950:                            exit_code=cmd_result.exit_code,
  scratch\old_app.py:5951:                            summary=cmd_result.summary,
  scratch\old_app.py:5952:                            error_code=cmd_result.error_code,
  scratch\old_app.py:5953:                            artifacts=cmd_result.artifacts,
  scratch\old_app.py:5954:                            suggested_next=cmd_result.suggested_next,
  scratch\old_app.py:5955:                            stdout_raw=cmd_result.stdout_raw,
  scratch\old_app.py:5956:                            stderr_raw=cmd_result.stderr_raw,
  scratch\old_app.py:5957:                        )
  scratch\old_app.py:5958:                    all_artifacts.extend(cmd_result.artifacts)
  scratch\old_app.py:5959:                    all_changed.files_created.extend(cmd_result.changed.files_created)
  scratch\old_app.py:5960:                    all_changed.files_modified.extend(cmd_result.changed.files_modified)
  scratch\old_app.py:5961:                    all_changed.files_deleted.extend(cmd_result.changed.files_deleted)
  scratch\old_app.py:5962:            
  scratch\old_app.py:5963:            elif step.type == "fs_write":
  scratch\old_app.py:5964:                if not step.path:
  scratch\old_app.py:5965:                    step_result = PlanStepResult(
  scratch\old_app.py:5966:                        id=step.id,
  scratch\old_app.py:5967:                        status="FAILED",
  scratch\old_app.py:5968:                        summary="Missing required field 'path' for fs_write step. Please 
provide the file path (e.g., 'folder_1/system.log').",
  scratch\old_app.py:5969:                        error_code="MISSING_FIELD",
  scratch\old_app.py:5970:                        suggested_next="change_command"
  scratch\old_app.py:5971:                    )
  scratch\old_app.py:5972:                elif step.content is None:
  scratch\old_app.py:5973:                    step_result = PlanStepResult(
  scratch\old_app.py:5974:                        id=step.id,
  scratch\old_app.py:5975:                        status="FAILED",
  scratch\old_app.py:5976:                        summary="Missing required field 'content' for fs_write step. Please 
provide the file content to write.",
  scratch\old_app.py:5977:                        error_code="MISSING_FIELD",
  scratch\old_app.py:5978:                        suggested_next="change_command"
  scratch\old_app.py:5979:                    )
  scratch\old_app.py:5980:                else:
  scratch\old_app.py:5981:                    try:
  scratch\old_app.py:5982:                        write_req = FsWriteRequest(
  scratch\old_app.py:5983:                            job_id=req.job_id,
  scratch\old_app.py:5984:                            path=step.path,
  scratch\old_app.py:5985:                            content=step.content,
  scratch\old_app.py:5986:                            encoding=step.encoding,
  scratch\old_app.py:5987:                            overwrite=step.overwrite
  scratch\old_app.py:5988:                        )
  scratch\old_app.py:5989:                        write_result = fs_write(write_req)
  scratch\old_app.py:5990:                        
  scratch\old_app.py:5991:                        step_result = PlanStepResult(
  scratch\old_app.py:5992:                            id=step.id,
  scratch\old_app.py:5993:                            status=write_result.status,
  scratch\old_app.py:5994:                            summary=write_result.summary,
  scratch\old_app.py:5995:                            error_code=write_result.error_code,
  scratch\old_app.py:5996:                            artifacts=write_result.artifacts,
  scratch\old_app.py:5997:                            suggested_next="continue" if write_result.status == "DONE" else 
"change_command"
  scratch\old_app.py:5998:                        )
  scratch\old_app.py:5999:                        all_artifacts.extend(write_result.artifacts)
  scratch\old_app.py:6000:                        all_changed.files_created.extend(write_result.changed.files_created)
  scratch\old_app.py:6001:                        
all_changed.files_modified.extend(write_result.changed.files_modified)
  scratch\old_app.py:6002:                        all_changed.files_deleted.extend(write_result.changed.files_deleted)
  scratch\old_app.py:6003:                    except HTTPException as e:
  scratch\old_app.py:6004:                        step_result = PlanStepResult(
  scratch\old_app.py:6005:                            id=step.id,
  scratch\old_app.py:6006:                            status="FAILED",
  scratch\old_app.py:6007:                            summary=str(e.detail),
  scratch\old_app.py:6008:                            error_code="PERMISSION_DENIED" if e.status_code == 400 else 
"INVALID_INPUT"
  scratch\old_app.py:6009:                        )
  scratch\old_app.py:6010:            
  scratch\old_app.py:6011:            elif step.type == "fs_read":
  scratch\old_app.py:6012:                if not step.path:
  scratch\old_app.py:6013:                    step_result = PlanStepResult(
  scratch\old_app.py:6014:                        id=step.id,
  scratch\old_app.py:6015:                        status="FAILED",
  scratch\old_app.py:6016:                        summary="Missing 'path' field for fs_read step",
  scratch\old_app.py:6017:                        error_code="MISSING_FIELD"
  scratch\old_app.py:6018:                    )
  scratch\old_app.py:6019:                else:
  scratch\old_app.py:6020:                    try:
  scratch\old_app.py:6021:                        read_req = FsReadRequest(
  scratch\old_app.py:6022:                            job_id=req.job_id,
  scratch\old_app.py:6023:                            path=step.path,
  scratch\old_app.py:6024:                            max_bytes=step.max_bytes
  scratch\old_app.py:6025:                        )
  scratch\old_app.py:6026:                        read_result = fs_read(read_req, request)
  scratch\old_app.py:6027:                        
  scratch\old_app.py:6028:                        step_result = PlanStepResult(
  scratch\old_app.py:6029:                            id=step.id,
  scratch\old_app.py:6030:                            status=read_result.status,
  scratch\old_app.py:6031:                            summary=read_result.summary,
  scratch\old_app.py:6032:                            error_code=read_result.error_code,
  scratch\old_app.py:6033:                            artifacts=read_result.artifacts,
  scratch\old_app.py:6034:                            content=read_result.content,
  scratch\old_app.py:6035:                            truncated=read_result.truncated,
  scratch\old_app.py:6036:                        )
  scratch\old_app.py:6037:                        all_artifacts.extend(read_result.artifacts)
  scratch\old_app.py:6038:                    except HTTPException as e:
  scratch\old_app.py:6039:                        step_result = PlanStepResult(
  scratch\old_app.py:6040:                            id=step.id,
  scratch\old_app.py:6041:                            status="FAILED",
  scratch\old_app.py:6042:                            summary=str(e.detail),
  scratch\old_app.py:6043:                            error_code="FILE_NOT_FOUND" if e.status_code == 404 else 
"PERMISSION_DENIED"
  scratch\old_app.py:6044:                        )
  scratch\old_app.py:6045:            
  scratch\old_app.py:6046:            elif step.type == "fs_list":
  scratch\old_app.py:6047:                if not step.path:
  scratch\old_app.py:6048:                    step_result = PlanStepResult(
  scratch\old_app.py:6049:                        id=step.id,
  scratch\old_app.py:6050:                        status="FAILED",
  scratch\old_app.py:6051:                        summary="Missing 'path' field for fs_list step",
  scratch\old_app.py:6052:                        error_code="MISSING_FIELD"
  scratch\old_app.py:6053:                    )
  scratch\old_app.py:6054:                else:
  scratch\old_app.py:6055:                    try:
  scratch\old_app.py:6056:                        list_req = FsListRequest(
  scratch\old_app.py:6057:                            job_id=req.job_id,
  scratch\old_app.py:6058:                            path=step.path,
  scratch\old_app.py:6059:                            pattern=step.pattern,
  scratch\old_app.py:6060:                            recursive=step.recursive,
  scratch\old_app.py:6061:                            directories_only=step.directories_only
  scratch\old_app.py:6062:                        )
  scratch\old_app.py:6063:                        list_result = fs_list(list_req, request)
  scratch\old_app.py:6064:                        
  scratch\old_app.py:6065:                        step_result = PlanStepResult(
  scratch\old_app.py:6066:                            id=step.id,
  scratch\old_app.py:6067:                            status=list_result.status,
  scratch\old_app.py:6068:                            summary=list_result.summary,
  scratch\old_app.py:6069:                            error_code=list_result.error_code,
  scratch\old_app.py:6070:                            artifacts=list_result.artifacts,
  scratch\old_app.py:6071:                            entries=list_result.entries,
  scratch\old_app.py:6072:                            truncated=list_result.truncated,
  scratch\old_app.py:6073:                        )
  scratch\old_app.py:6074:                        all_artifacts.extend(list_result.artifacts)
  scratch\old_app.py:6075:                    except HTTPException as e:
  scratch\old_app.py:6076:                        step_result = PlanStepResult(
  scratch\old_app.py:6077:                            id=step.id,
  scratch\old_app.py:6078:                            status="FAILED",
  scratch\old_app.py:6079:                            summary=str(e.detail),
  scratch\old_app.py:6080:                            error_code="PERMISSION_DENIED" if e.status_code == 400 else 
"INVALID_INPUT"
  scratch\old_app.py:6081:                        )
  scratch\old_app.py:6082:            
  scratch\old_app.py:6083:            else:
  scratch\old_app.py:6084:                step_result = PlanStepResult(
  scratch\old_app.py:6085:                    id=step.id,
  scratch\old_app.py:6086:                    status="FAILED",
  scratch\old_app.py:6087:                    summary=f"Unknown step type: {step.type}",
  scratch\old_app.py:6088:                    error_code="UNKNOWN_TYPE"
  scratch\old_app.py:6089:                )
  scratch\old_app.py:6090:            
  scratch\old_app.py:6091:            results.append(step_result)
  scratch\old_app.py:6092:            
  scratch\old_app.py:6093:            append_event(req.job_id, {
  scratch\old_app.py:6094:                "level": "info" if step_result.status == "DONE" else "warn",
  scratch\old_app.py:6095:                "type": "plan_step_end",
  scratch\old_app.py:6096:                "step_id": step.id,
  scratch\old_app.py:6097:                "status": step_result.status
  scratch\old_app.py:6098:            })
  scratch\old_app.py:6099:            
  scratch\old_app.py:6100:            # Fail fast: stop if step failed and fail_fast is True
  scratch\old_app.py:6101:            if req.fail_fast and step_result.status not in ["DONE", "OK"]:
  scratch\old_app.py:6102:                append_event(req.job_id, {
  scratch\old_app.py:6103:                    "level": "warn",
  scratch\old_app.py:6104:                    "type": "plan_failed_fast",
  scratch\old_app.py:6105:                    "failed_step_id": step.id
  scratch\old_app.py:6106:                })
  scratch\old_app.py:6107:                if step_result.status == "NEED_APPROVAL":
  scratch\old_app.py:6108:                    return PlanExecuteResponse(
  scratch\old_app.py:6109:                        status="NEED_APPROVAL",
  scratch\old_app.py:6110:                        job_id=req.job_id,
  scratch\old_app.py:6111:                        summary=f"Plan paused at step '{step.id}' awaiting approval: 
{step_result.summary}",
  scratch\old_app.py:6112:                        failed_step_id=step.id,
  scratch\old_app.py:6113:                        steps=results,
  scratch\old_app.py:6114:                        artifacts=all_artifacts,
  scratch\old_app.py:6115:                        changed=all_changed
  scratch\old_app.py:6116:                    )
  scratch\old_app.py:6117:                # Fix: Return RETRYABLE_ERROR if step status is RETRYABLE_ERROR (don't 
convert to FAILED)
  scratch\old_app.py:6118:                if step_result.status == "RETRYABLE_ERROR":
  scratch\old_app.py:6119:                    return PlanExecuteResponse(
  scratch\old_app.py:6120:                        status="RETRYABLE_ERROR",
  scratch\old_app.py:6121:                        job_id=req.job_id,
  scratch\old_app.py:6122:                        summary=f"Plan execution stopped at step '{step.id}' due to 
timeout/retryable error: {step_result.summary}",
  scratch\old_app.py:6123:                        failed_step_id=step.id,
  scratch\old_app.py:6124:                        steps=results,
  scratch\old_app.py:6125:                        artifacts=all_artifacts,
  scratch\old_app.py:6126:                        changed=all_changed
  scratch\old_app.py:6127:                    )
  scratch\old_app.py:6128:                return PlanExecuteResponse(
  scratch\old_app.py:6129:                    status="FAILED",
  scratch\old_app.py:6130:                    job_id=req.job_id,
  scratch\old_app.py:6131:                    summary=f"Plan execution stopped at step '{step.id}': 
{step_result.summary}",
  scratch\old_app.py:6132:                    failed_step_id=step.id,
  scratch\old_app.py:6133:                    steps=results,
  scratch\old_app.py:6134:                    artifacts=all_artifacts,
  scratch\old_app.py:6135:                    changed=all_changed
  scratch\old_app.py:6136:                )
  scratch\old_app.py:6137:        
  scratch\old_app.py:6138:        # All steps completed
  scratch\old_app.py:6139:        # Fix: Count both "DONE" and "OK" as successful (consistent with fail_fast check)
  scratch\old_app.py:6140:        success_count = sum(1 for r in results if r.status in ["DONE", "OK"])
  scratch\old_app.py:6141:        
  scratch\old_app.py:6142:        # Fix: Coi RETRYABLE_ERROR l├á failed (timeout kh├┤ng n├¬n ─æ╞░ß╗úc coi l├á success)
  scratch\old_app.py:6143:        has_failed = any(r.status in ["FAILED", "RETRYABLE_ERROR"] for r in results)
  scratch\old_app.py:6144:        has_retryable_error = any(r.status == "RETRYABLE_ERROR" for r in results)
  scratch\old_app.py:6145:        has_need_approval = any(r.status == "NEED_APPROVAL" for r in results)
  scratch\old_app.py:6146:        
  scratch\old_app.py:6147:        if has_failed:
  scratch\old_app.py:6148:            # Fix: Trß║ú RETRYABLE_ERROR nß║┐u c├│ step timeout (─æß╗â caller biß║┐t phß║úi 
retry)
  scratch\old_app.py:6149:            if has_retryable_error and not any(r.status == "FAILED" for r in results):
  scratch\old_app.py:6150:                final_status = "RETRYABLE_ERROR"
  scratch\old_app.py:6151:                summary = f"Plan completed with retryable errors (timeout). 
{success_count}/{len(results)} steps successful."
  scratch\old_app.py:6152:            else:
  scratch\old_app.py:6153:                final_status = "FAILED"
  scratch\old_app.py:6154:                summary = f"Completed {len(results)} steps ({success_count} successful)."
  scratch\old_app.py:6155:            failed_step_id = None
  scratch\old_app.py:6156:        elif has_need_approval:
  scratch\old_app.py:6157:            final_status = "NEED_APPROVAL"
  scratch\old_app.py:6158:            pending = [r.id for r in results if r.status == "NEED_APPROVAL"]
  scratch\old_app.py:6159:            first_pending = pending[0] if pending else None
  scratch\old_app.py:6160:            summary = f"Plan paused awaiting approval for step(s): {', '.join(pending)}. 
Completed {success_count}/{len(results)}."
  scratch\old_app.py:6161:            failed_step_id = first_pending
  scratch\old_app.py:6162:        else:
  scratch\old_app.py:6163:            final_status = "DONE"
  scratch\old_app.py:6164:            summary = f"Plan completed successfully. {success_count}/{len(results)} steps 
successful."
  scratch\old_app.py:6165:            failed_step_id = None
  scratch\old_app.py:6166:        
  scratch\old_app.py:6167:        # Fix: Append plan_completed event with final_status to prevent regress from 
RETRYABLE_ERROR to DONE
  scratch\old_app.py:6168:        event_level = "info"
  scratch\old_app.py:6169:        if final_status == "FAILED":
  scratch\old_app.py:6170:            event_level = "error"
  scratch\old_app.py:6171:        elif final_status == "RETRYABLE_ERROR":
  scratch\old_app.py:6172:            event_level = "warn"
  scratch\old_app.py:6173:        elif final_status == "NEED_APPROVAL":
  scratch\old_app.py:6174:            event_level = "warn"
  scratch\old_app.py:6175:        
  scratch\old_app.py:6176:        append_event(req.job_id, {
  scratch\old_app.py:6177:            "level": event_level,
  scratch\old_app.py:6178:            "type": "plan_completed",
  scratch\old_app.py:6179:            "total_steps": len(results),
  scratch\old_app.py:6180:            "successful_steps": success_count,
  scratch\old_app.py:6181:            "final_status": final_status  # Fix: Include final_status in event
  scratch\old_app.py:6182:        })
  scratch\old_app.py:6183:        
  scratch\old_app.py:6184:        return PlanExecuteResponse(
  scratch\old_app.py:6185:            status=final_status,
  scratch\old_app.py:6186:            job_id=req.job_id,
  scratch\old_app.py:6187:            summary=summary,
  scratch\old_app.py:6188:            failed_step_id=failed_step_id,
  scratch\old_app.py:6189:            steps=results,
  scratch\old_app.py:6190:            artifacts=all_artifacts,
  scratch\old_app.py:6191:            changed=all_changed
  scratch\old_app.py:6192:        )
  scratch\old_app.py:6193:    except HTTPException:
  scratch\old_app.py:6194:        raise
  scratch\old_app.py:6195:    except Exception as e:
  scratch\old_app.py:6196:        append_event(req.job_id, {"level": "error", "type": "plan_error", "error": str(e)})
  scratch\old_app.py:6197:        raise HTTPException(status_code=500, detail=f"Plan execution failed: {str(e)}")
  scratch\old_app.py:6198:
  scratch\old_app.py:6199:@app.delete("/v1/jobs/{job_id}", dependencies=[Depends(auth_dep)])
  scratch\old_app.py:6200:def delete_job(job_id: str):
  scratch\old_app.py:6201:    """Delete a job and all its artifacts/logs."""
  scratch\old_app.py:6202:    try:
  scratch\old_app.py:6203:        jd = job_dir(job_id)
  scratch\old_app.py:6204:        if not jd.exists():
  scratch\old_app.py:6205:            raise HTTPException(status_code=404, detail="Job not found")
  scratch\old_app.py:6206:        
  scratch\old_app.py:6207:        # Delete entire job directory
  scratch\old_app.py:6208:        shutil.rmtree(jd)
  scratch\old_app.py:6209:        
  scratch\old_app.py:6210:        # Clean up per-job locks if exist
  scratch\old_app.py:6211:        with _lock_lock:
  scratch\old_app.py:6212:            _event_locks.pop(job_id, None)
  scratch\old_app.py:6213:            _approval_locks.pop(job_id, None)
  scratch\old_app.py:6214:        
  scratch\old_app.py:6215:        # Clean up terminal sessions for this job
  scratch\old_app.py:6216:        with _term_lock:
  scratch\old_app.py:6217:            sessions_to_remove = [sid for sid, sess in _term_sessions.items() if 
sess.get("job_id") == job_id]
  scratch\old_app.py:6218:            for sid in sessions_to_remove:
  scratch\old_app.py:6219:                _cleanup_term_session(sid)
  scratch\old_app.py:6220:        
  scratch\old_app.py:6221:        return {"status": "DONE", "message": f"Job {job_id} and all artifacts deleted"}
  scratch\old_app.py:6222:    except HTTPException:
  scratch\old_app.py:6223:        raise
  scratch\old_app.py:6224:    except Exception as e:
  scratch\old_app.py:6225:        raise HTTPException(status_code=500, detail=f"Failed to delete job: {str(e)}")
  scratch\old_app.py:6226:
  scratch\old_app.py:6227:# -------------------------
  scratch\old_app.py:6228:# Interactive Terminal Session Endpoints
  scratch\old_app.py:6229:# -------------------------
  scratch\old_app.py:6230:@app.post("/v1/term/start", response_model=TermStartResponse, 
dependencies=[Depends(auth_dep)])
  scratch\old_app.py:6231:def term_start(req: TermStartRequest):
  scratch\old_app.py:6232:    """Start an interactive terminal session."""
  scratch\old_app.py:6233:    try:
  scratch\old_app.py:6234:        # Load meta to check policy
  scratch\old_app.py:6235:        meta = load_job_meta(req.job_id)
  scratch\old_app.py:6236:        workspace_path = pathlib.Path(meta.get("workspace_path", "."))
  scratch\old_app.py:6237:
  scratch\old_app.py:6238:        # Hardening: Block Windows reserved names in command or cwd
  scratch\old_app.py:6239:        if sys.platform == "win32":
  scratch\old_app.py:6240:            validate_windows_reserved(req.command)
  scratch\old_app.py:6241:            if req.cwd:
  scratch\old_app.py:6242:                validate_windows_reserved(req.cwd)
  scratch\old_app.py:6243:        
  scratch\old_app.py:6244:        policy = meta.get("policy", {})
  scratch\old_app.py:6245:        
  scratch\old_app.py:6246:        # Resolve relative cwd against workspace
  scratch\old_app.py:6247:        resolved_cwd = resolve_job_cwd(req.job_id, req.cwd)
  scratch\old_app.py:6248:        
  scratch\old_app.py:6249:        # Check workspace jail
  scratch\old_app.py:6250:        validate_path_security(req.job_id, resolved_cwd)
  scratch\old_app.py:6251:        
  scratch\old_app.py:6252:        # Check network policy
  scratch\old_app.py:6253:        check_network_allowed(req.job_id, req.command)
  scratch\old_app.py:6254:        
  scratch\old_app.py:6255:        # Check admin requirement
  scratch\old_app.py:6256:        # When requires_admin=true, we will elevate the terminal (open admin terminal window)
  scratch\old_app.py:6257:        # instead of rejecting. The elevation will be handled in the shell command 
construction below.
  scratch\old_app.py:6258:        
  scratch\old_app.py:6259:        # Generate session ID
  scratch\old_app.py:6260:        session_id = f"term_{uuid.uuid4().hex[:12]}"
  scratch\old_app.py:6261:        
  scratch\old_app.py:6262:        # Store metadata for auto-renewal (in case session times out)
  scratch\old_app.py:6263:        with _term_lock:
  scratch\old_app.py:6264:            _term_session_metadata[session_id] = {
  scratch\old_app.py:6265:                "job_id": req.job_id,
  scratch\old_app.py:6266:                "shell": req.shell,
  scratch\old_app.py:6267:                "cwd": req.cwd,
  scratch\old_app.py:6268:                "command": req.command,
  scratch\old_app.py:6269:                "timeout_sec": req.timeout_sec,
  scratch\old_app.py:6270:                "force_pty": req.force_pty,
  scratch\old_app.py:6271:                "requires_admin": req.requires_admin,
  scratch\old_app.py:6272:                "show_console": req.show_console
  scratch\old_app.py:6273:            }
  scratch\old_app.py:6274:        
  scratch\old_app.py:6275:        # Prepare command with admin elevation if needed
  scratch\old_app.py:6276:        if req.shell == "cmd":
  scratch\old_app.py:6277:            # For cmd.exe, handle Unicode
  scratch\old_app.py:6278:            if any(ord(c) > 127 for c in req.command):
  scratch\old_app.py:6279:                command = f"chcp 65001>nul & {req.command}"
  scratch\old_app.py:6280:            else:
  scratch\old_app.py:6281:                command = req.command
  scratch\old_app.py:6282:            
  scratch\old_app.py:6283:            if req.requires_admin and sys.platform == "win32":
  scratch\old_app.py:6284:                # Windows: Use Start-Process with Verb="RunAs" to open new admin cmd window
  scratch\old_app.py:6285:                # This will show UAC prompt and open a new admin cmd window
  scratch\old_app.py:6286:                if req.show_console:
  scratch\old_app.py:6287:                    # Show console window: use -WindowStyle Normal
  scratch\old_app.py:6288:                    ps_elevate_cmd = f'Start-Process cmd.exe -ArgumentList "/c {command}" 
-Verb RunAs -WindowStyle Normal'
  scratch\old_app.py:6289:                else:
  scratch\old_app.py:6290:                    # Hide elevated console reliably: use -WindowStyle Hidden (NoNewWindow 
is unreliable with RunAs)
  scratch\old_app.py:6291:                    ps_elevate_cmd = f'Start-Process cmd.exe -ArgumentList "/c {command}" 
-Verb RunAs -WindowStyle Hidden'
  scratch\old_app.py:6292:                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
  scratch\old_app.py:6293:            else:
  scratch\old_app.py:6294:                # Use /k to keep the session alive for interactive terminals (term/start)
  scratch\old_app.py:6295:                # /c would close the window/session immediately after command finishes
  scratch\old_app.py:6296:                shell_cmd = ["cmd.exe", "/k", command]
  scratch\old_app.py:6297:        else:  # powershell
  scratch\old_app.py:6298:            # Force UTF-8 console encoding for more stable interactive output
  scratch\old_app.py:6299:            ps_prefix = 
"$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; 
[Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
  scratch\old_app.py:6300:            full_command = ps_prefix + req.command
  scratch\old_app.py:6301:            
  scratch\old_app.py:6302:            if req.requires_admin and sys.platform == "win32":
  scratch\old_app.py:6303:                # Windows: Use Start-Process with Verb="RunAs" to open new admin PowerShell 
window
  scratch\old_app.py:6304:                # This will show UAC prompt and open a new admin PowerShell window
  scratch\old_app.py:6305:                if req.show_console:
  scratch\old_app.py:6306:                    # Show console window: use -WindowStyle Normal
  scratch\old_app.py:6307:                    ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList 
"-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle Normal'
  scratch\old_app.py:6308:                else:
  scratch\old_app.py:6309:                    # Hide elevated console reliably: use -WindowStyle Hidden (NoNewWindow 
is unreliable with RunAs)
  scratch\old_app.py:6310:                    ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList 
"-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle Hidden'
  scratch\old_app.py:6311:                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
  scratch\old_app.py:6312:            elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == 
"darwin"):
  scratch\old_app.py:6313:                # Linux/macOS: Use sudo to elevate
  scratch\old_app.py:6314:                if req.shell == "powershell":
  scratch\old_app.py:6315:                    shell_cmd = ["sudo", "powershell", "-NoProfile", "-Command", 
full_command]
  scratch\old_app.py:6316:                else:
  scratch\old_app.py:6317:                    shell_cmd = ["sudo", req.shell, "-c", full_command]
  scratch\old_app.py:6318:            else:
  scratch\old_app.py:6319:                # Add -NoExit to keep the session alive for interactive terminals
  scratch\old_app.py:6320:                shell_cmd = ["powershell.exe", "-NoExit", "-NoProfile", "-Command", 
full_command]
  scratch\old_app.py:6321:        
  scratch\old_app.py:6322:        # Prefer PTY if available; fallback to PIPE.
  scratch\old_app.py:6323:        kind, pty_proc = _spawn_winpty_if_available(shell_cmd, resolved_cwd)
  scratch\old_app.py:6324:        if req.force_pty and kind != "pty":
  scratch\old_app.py:6325:            return TermStartResponse(
  scratch\old_app.py:6326:                status="FAILED",
  scratch\old_app.py:6327:                session_id="",
  scratch\old_app.py:6328:                summary="force_pty=true but PTY is not available (install pywinpty or enable 
ConPTY/winpty).",
  scratch\old_app.py:6329:                suggested_next="ask_user"  # User needs to fix PTY setup
  scratch\old_app.py:6330:            )
  scratch\old_app.py:6331:        
  scratch\old_app.py:6332:        if kind == "pty" and pty_proc is not None:
  scratch\old_app.py:6333:            session = {
  scratch\old_app.py:6334:                "job_id": req.job_id,
  scratch\old_app.py:6335:                "kind": "pty",
  scratch\old_app.py:6336:                "process": pty_proc,
  scratch\old_app.py:6337:                "lock": threading.Lock(),
  scratch\old_app.py:6338:                "data_event": threading.Event(),
  scratch\old_app.py:6339:                "stdout_buf": bytearray(),
  scratch\old_app.py:6340:                "stderr_buf": bytearray(),
  scratch\old_app.py:6341:                "stdout_base": 0,
  scratch\old_app.py:6342:                "stderr_base": 0,
  scratch\old_app.py:6343:                "created_at": _now(),
  scratch\old_app.py:6344:                "start_time": _now(),  # Store start time for timeout enforcement
  scratch\old_app.py:6345:                "timeout_sec": req.timeout_sec,  # Store timeout for enforcement
  scratch\old_app.py:6346:                "last_activity": _now(),
  scratch\old_app.py:6347:            }
  scratch\old_app.py:6348:            # Reader thread for PTY output (merged)
  scratch\old_app.py:6349:            def _pty_drain():
  scratch\old_app.py:6350:                while True:
  scratch\old_app.py:6351:                    try:
  scratch\old_app.py:6352:                        chunk = pty_proc.read(TERM_READ_CHUNK_BYTES)
  scratch\old_app.py:6353:                        if not chunk:
  scratch\old_app.py:6354:                            break
  scratch\old_app.py:6355:                        if isinstance(chunk, str):
  scratch\old_app.py:6356:                            chunk = chunk.encode("utf-8", errors="replace")
  scratch\old_app.py:6357:                        with session["lock"]:
  scratch\old_app.py:6358:                            session["stdout_buf"].extend(chunk)
  scratch\old_app.py:6359:                            session["stdout_base"] = _trim_buffer(session["stdout_buf"], 
session["stdout_base"])
  scratch\old_app.py:6360:                            session["data_event"].set()
  scratch\old_app.py:6361:                    except Exception:
  scratch\old_app.py:6362:                        break


