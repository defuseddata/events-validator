
swagger: '2.0'
info:
  title: events-validator-api
  version: 1.0.0
schemes:
  - https
produces:
  - application/json
paths:
  /eventsValidator:
    post:
      summary: validateEvents
      operationId: eventsValidator
      x-google-backend:
        address: ${run_uri}
      security:
        - api_key: [${api_key}]
      parameters:
        - in: body
          name: payload
          required: true
          schema:
            type: object
      responses:
        '200':
          description: OK
          schema:
            type: string
  /eventsValidator/{workspace}:
    post:
      summary: validateEventsInWorkspace
      operationId: eventsValidatorWorkspace
      x-google-backend:
        address: ${run_uri}
        # The validator reads the workspace from req.path, so the full path must reach it.
        path_translation: APPEND_PATH_TO_ADDRESS
      security:
        - api_key: [${api_key}]
      parameters:
        - in: path
          name: workspace
          required: true
          type: string
        - in: body
          name: payload
          required: true
          schema:
            type: object
      responses:
        '200':
          description: OK
          schema:
            type: string
securityDefinitions:
  api_key:
    type: apiKey
    name: key
    in: query
