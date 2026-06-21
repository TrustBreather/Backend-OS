"""
Playbook Executor - Execute playbooks with dependency resolution and rollback
"""
from typing import Dict, Any, Optional, List
from device_plane.utils.playbook_loader import PlaybookDefinition, PlaybookStep, get_loader
from device_plane.utils.verb_executor import VerbExecutor, VerbExecutionResult

class PlaybookExecutionResult:
    """Result of playbook execution"""
    def __init__(self, playbook_id: str, status: str, step_results: Dict[str, VerbExecutionResult], overall_output: Dict[str, Any], error: Optional[str] = None):
        self.playbook_id = playbook_id
        self.status = status  # "OK", "FAILED", "PARTIAL"
        self.step_results = step_results
        self.overall_output = overall_output
        self.error = error

class PlaybookExecutor:
    """Execute playbooks with dependency resolution"""
    
    def __init__(self, verb_executor: Optional[VerbExecutor] = None, playbook_loader=None):
        self.verb_executor = verb_executor or VerbExecutor()
        self.playbook_loader = playbook_loader or get_loader()
    
    def execute_playbook(self, playbook_id: str, job_id: str, parameters: Dict[str, Any] = None, api_client=None) -> PlaybookExecutionResult:
        """
        Execute a playbook
        
        Args:
            playbook_id: Playbook identifier
            job_id: Job ID for execution context
            parameters: Input parameters for playbook
            api_client: API client to call kernel endpoints
        
        Returns:
            PlaybookExecutionResult
        """
        playbook = self.playbook_loader.get_playbook(playbook_id)
        if not playbook:
            return PlaybookExecutionResult(
                playbook_id=playbook_id,
                status="FAILED",
                step_results={},
                overall_output={},
                error=f"Playbook not found: {playbook_id}"
            )
        
        if parameters is None:
            parameters = {}
        
        # Resolve step dependencies
        execution_order = self._resolve_dependencies(playbook.steps)
        
        step_results: Dict[str, VerbExecutionResult] = {}
        step_outputs: Dict[str, Any] = {}
        
        try:
            # Execute steps in order
            for step_id in execution_order:
                step = next(s for s in playbook.steps if s.id == step_id)
                
                # Check condition
                if step.condition:
                    if not self._evaluate_condition(step.condition, step_outputs):
                        continue  # Skip this step
                
                # Merge parameters
                step_params = {**parameters, **step.parameters}
                
                # Execute verb (support both verb and verb_id)
                verb_id = step.verb if hasattr(step, 'verb') else getattr(step, 'verb_id', step.verb)
                result = self.verb_executor.execute_verb(
                    verb_id,
                    job_id,
                    step_params,
                    api_client
                )
                
                step_results[step.id] = result
                step_outputs[step.id] = result.output
                
                # Check if step failed
                if result.status == "FAILED":
                    # Execute rollback if defined
                    if playbook.rollback:
                        self._execute_rollback(playbook.rollback, job_id, step_outputs, api_client)
                    
                    return PlaybookExecutionResult(
                        playbook_id=playbook_id,
                        status="FAILED",
                        step_results=step_results,
                        overall_output=step_outputs,
                        error=f"Step {step.id} failed: {result.error}"
                    )
            
            # Verify results
            if playbook.verify:
                verification = self._verify_results(playbook.verify, step_outputs)
                if not verification["valid"]:
                    return PlaybookExecutionResult(
                        playbook_id=playbook_id,
                        status="FAILED",
                        step_results=step_results,
                        overall_output=step_outputs,
                        error=f"Verification failed: {verification['errors']}"
                    )
            
            return PlaybookExecutionResult(
                playbook_id=playbook_id,
                status="OK",
                step_results=step_results,
                overall_output=step_outputs,
                error=None
            )
            
        except Exception as e:
            # Execute rollback on exception
            if playbook.rollback:
                self._execute_rollback(playbook.rollback, job_id, step_outputs, api_client)
            
            return PlaybookExecutionResult(
                playbook_id=playbook_id,
                status="FAILED",
                step_results=step_results,
                overall_output=step_outputs,
                error=f"Execution error: {e}"
            )
    
    def _resolve_dependencies(self, steps: List[PlaybookStep]) -> List[str]:
        """Resolve step execution order based on dependencies (topological sort)"""
        # Build dependency graph
        graph: Dict[str, List[str]] = {step.id: step.depends_on for step in steps}
        
        # Topological sort
        in_degree = {step.id: 0 for step in steps}
        for step in steps:
            for dep in step.depends_on:
                if dep in in_degree:
                    in_degree[step.id] += 1
        
        queue = [step_id for step_id, degree in in_degree.items() if degree == 0]
        result = []
        
        while queue:
            step_id = queue.pop(0)
            result.append(step_id)
            
            for step in steps:
                if step_id in step.depends_on:
                    in_degree[step.id] -= 1
                    if in_degree[step.id] == 0:
                        queue.append(step.id)
        
        return result
    
    def _evaluate_condition(self, condition: str, step_outputs: Dict[str, Any]) -> bool:
        """Evaluate condition expression (NO eval - safe JSON-based evaluation)"""
        from device_plane.utils.playbook_condition_evaluator import evaluate_condition
        try:
            return evaluate_condition(condition, step_outputs)
        except Exception as e:
            # On error, default to False (skip step)
            return False
    
    def _verify_results(self, verify, step_outputs: Dict[str, Any]) -> Dict[str, Any]:
        """Verify playbook results"""
        errors = []
        
        # Check verification expressions (NO eval - safe evaluation)
        if hasattr(verify, 'checks') and verify.checks:
            from device_plane.utils.playbook_condition_evaluator import evaluate_condition
            for check_expr in verify.checks:
                try:
                    result = evaluate_condition(check_expr, step_outputs)
                    if not result:
                        errors.append(f"Check failed: {check_expr}")
                except Exception as e:
                    errors.append(f"Check evaluation error: {check_expr} - {e}")
        
        # Check required evidence
        if hasattr(verify, 'evidence') and verify.evidence:
            # This would check artifacts from step results
            # For now, just log
            pass
        
        return {
            "valid": len(errors) == 0,
            "errors": errors
        }
    
    def _execute_rollback(self, rollback_steps: List, job_id: str, step_outputs: Dict[str, Any], api_client):
        """Execute rollback steps"""
        from device_plane.utils.playbook_loader import PlaybookRollback
        
        for rollback_def in rollback_steps:
            if isinstance(rollback_def, dict):
                rollback = PlaybookRollback(**rollback_def)
            else:
                rollback = rollback_def
            
            # Check condition
            if rollback.condition:
                if not self._evaluate_condition(rollback.condition, step_outputs):
                    continue  # Skip this rollback step
            
            # Execute rollback verb
            try:
                result = self.verb_executor.execute_verb(
                    rollback.verb,
                    job_id,
                    rollback.parameters,
                    api_client
                )
                # Log rollback result (could be added to events)
            except Exception as e:
                # Log rollback error but don't fail
                print(f"Rollback step {rollback.verb} failed: {e}")

