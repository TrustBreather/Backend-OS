import sys

def run():
    yaml_file = 'openapi_kernel_only.yaml'
    with open(yaml_file, 'r', encoding='utf-8') as f:
        content = f.read()

    schemas = """
    UISnapshotRequest:
      type: object
      properties:
        job_id: { type: string }
        mode: { type: string, enum: [desktop, window, region], default: desktop }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        width: { type: integer, nullable: true }
        height: { type: integer, nullable: true }
        ocr_enabled: { type: boolean, default: true }
        ui_tree_enabled: { type: boolean, default: true }
        ocr_lang: { type: string, default: "eng+vie" }
        max_ocr_blocks: { type: integer, default: 500 }
      required: [job_id]

    OCRBlock:
      type: object
      properties:
        text: { type: string }
        conf: { type: number }
        rect: { type: array, items: { type: integer } }
      required: [text, conf, rect]

    UIElement:
      type: object
      properties:
        type: { type: string }
        text: { type: string, nullable: true }
        rect: { type: array, items: { type: integer }, nullable: true }
        control_id: { type: string, nullable: true }
        enabled: { type: boolean, default: true }
      required: [type]

    UISnapshotResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        artifact: { $ref: "#/components/schemas/ArtifactRef", nullable: true }
        ocr_text: { type: string, nullable: true }
        ocr_blocks: { type: array, items: { $ref: "#/components/schemas/OCRBlock" } }
        ui_elements: { type: array, items: { $ref: "#/components/schemas/UIElement" } }
        active_window: { type: object, nullable: true }
        origin: { type: array, items: { type: integer } }
        summary: { type: string }
      required: [status, summary]

    UIFindTextRequest:
      type: object
      properties:
        job_id: { type: string }
        text: { type: string }
        artifact_id: { type: string, nullable: true }
        mode: { type: string, enum: [desktop, window, region], default: desktop }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        width: { type: integer, nullable: true }
        height: { type: integer, nullable: true }
        case_sensitive: { type: boolean, default: false }
        ocr_lang: { type: string, default: "eng+vie" }
      required: [job_id, text]

    UIFindTextResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        matches: { type: array, items: { $ref: "#/components/schemas/OCRBlock" } }
        origin: { type: array, items: { type: integer } }
        summary: { type: string }
      required: [status, summary]

    UIClickTextRequest:
      type: object
      properties:
        job_id: { type: string }
        text: { type: string }
        mode: { type: string, enum: [desktop, window, region], default: desktop }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        width: { type: integer, nullable: true }
        height: { type: integer, nullable: true }
        button: { type: string, enum: [left, right, middle], default: left }
        case_sensitive: { type: boolean, default: false }
        ocr_lang: { type: string, default: "eng+vie" }
        max_ocr_blocks: { type: integer, default: 800 }
      required: [job_id, text]

    UIClickTextResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        summary: { type: string }
        clicked: { type: boolean, default: false }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        matched_text: { type: string, nullable: true }
        rect: { type: array, items: { type: integer }, nullable: true }
      required: [status, summary]

    UIWaitTextRequest:
      type: object
      properties:
        job_id: { type: string }
        expect_text: { type: string }
        timeout_ms: { type: integer, default: 10000 }
        mode: { type: string, enum: [desktop, window, region], default: desktop }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        width: { type: integer, nullable: true }
        height: { type: integer, nullable: true }
        window_title: { type: string, nullable: true }
        ocr_lang: { type: string, default: "eng+vie" }
        max_ocr_blocks: { type: integer, default: 800 }
        poll_interval_ms: { type: integer, default: 500 }
      required: [job_id, expect_text]

    UIWaitTextResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        matched: { type: boolean, default: false }
        ocr_text: { type: string }
        ocr_blocks: { type: array, items: { $ref: "#/components/schemas/OCRBlock" } }
        snapshot_artifact_id: { type: string, nullable: true }
        summary: { type: string }
        clicked: { type: boolean, default: false }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        matched_text: { type: string, nullable: true }
        rect: { type: array, items: { type: integer }, nullable: true }
      required: [status, summary]

    UIClickRequest:
      type: object
      properties:
        job_id: { type: string }
        x: { type: integer, nullable: true }
        y: { type: integer, nullable: true }
        control_id: { type: string, nullable: true }
        button: { type: string, enum: [left, right, middle], default: left }
        window_title: { type: string, nullable: true }
      required: [job_id]

    UIClickResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        summary: { type: string }
      required: [status, summary]

    UITypeRequest:
      type: object
      properties:
        job_id: { type: string }
        text: { type: string }
        delay_ms: { type: integer, default: 50 }
        window_title: { type: string, nullable: true }
      required: [job_id, text]

    UITypeResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        summary: { type: string }
      required: [status, summary]

    UIKeyRequest:
      type: object
      properties:
        job_id: { type: string }
        key: { type: string }
        window_title: { type: string, nullable: true }
      required: [job_id, key]

    UIKeyResponse:
      type: object
      properties:
        status: { $ref: "#/components/schemas/Status" }
        summary: { type: string }
      required: [status, summary]
"""
    paths = """
  /v1/ui/snapshot:
    post:
      summary: Take a screenshot
      operationId: uiSnapshot
      x-openai-isConsequential: false
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UISnapshotRequest" }
      responses:
        "200":
          description: Snapshot successful
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UISnapshotResponse" }

  /v1/ui/find_text:
    post:
      summary: Find text on screen
      operationId: uiFindText
      x-openai-isConsequential: false
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UIFindTextRequest" }
      responses:
        "200":
          description: Text found
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UIFindTextResponse" }

  /v1/ui/click:
    post:
      summary: Click on coordinate
      operationId: uiClick
      x-openai-isConsequential: true
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UIClickRequest" }
      responses:
        "200":
          description: Click successful
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UIClickResponse" }

  /v1/ui/type:
    post:
      summary: Type text
      operationId: uiType
      x-openai-isConsequential: true
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UITypeRequest" }
      responses:
        "200":
          description: Type successful
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UITypeResponse" }

  /v1/ui/key:
    post:
      summary: Press a key
      operationId: uiKey
      x-openai-isConsequential: true
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UIKeyRequest" }
      responses:
        "200":
          description: Key pressed
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UIKeyResponse" }

  /v1/ui/wait_text:
    post:
      summary: Wait for text on screen
      operationId: uiWaitText
      x-openai-isConsequential: false
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UIWaitTextRequest" }
      responses:
        "200":
          description: Text found
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UIWaitTextResponse" }

  /v1/ui/click_text:
    post:
      summary: Click text on screen
      operationId: uiClickText
      x-openai-isConsequential: true
      requestBody:
        required: true
        content:
          application/json:
            schema: { $ref: "#/components/schemas/UIClickTextRequest" }
      responses:
        "200":
          description: Text clicked
          content:
            application/json:
              schema: { $ref: "#/components/schemas/UIClickTextResponse" }
"""
    import yaml
    
    try:
        new_schemas = yaml.safe_load(schemas)
        new_paths = yaml.safe_load(paths)
    except Exception as e:
        print(f"Error parsing YAML string: {e}")
        return

    try:
        spec = yaml.safe_load(content)
    except Exception as e:
        print(f"Error parsing target YAML: {e}")
        return

    if "components" not in spec:
        spec["components"] = {"schemas": {}}
    elif "schemas" not in spec["components"]:
        spec["components"]["schemas"] = {}
        
    for k, v in new_schemas.items():
        spec["components"]["schemas"][k] = v
        
    if "paths" not in spec:
        spec["paths"] = {}
        
    for k, v in new_paths.items():
        spec["paths"][k] = v

    class NoAliasDumper(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    with open(yaml_file, 'w', encoding='utf-8') as f:
        yaml.dump(spec, f, Dumper=NoAliasDumper, sort_keys=False, allow_unicode=True)

if __name__ == '__main__':
    run()
