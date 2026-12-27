# AI Assistance Disclosure

## AI-Assisted Engineering Approach

Tomato Live was developed through an AI-assisted software engineering workflow. I used ChatGPT and Codex as development assistants to explore technical alternatives, accelerate implementation, investigate edge cases and improve software quality.

I coordinated the development process by interpreting the problem requirements, establishing implementation priorities, evaluating proposed solutions, integrating and adapting code, validating application behavior and managing the cloud deployment.

## Development Process

- **System Design and Decision-Making:** I worked through architectural alternatives and their trade-offs with ChatGPT, focusing on asynchronous dispatch, transactional consistency, rider capacity, geospatial indexing and real-time communication. Implementation decisions were evaluated against correctness, complexity, performance and the challenge requirements.
- **Implementation and Integration:** AI-assisted code generation helped establish and extend the backend. I integrated the application components, worked with the API contracts and environment configuration, adapted the customer-support response logic, and resolved integration issues through direct testing and debugging.
- **Optimization and Validation:** I evaluated optional route-batching and surge-aware scheduling approaches, incorporated the selected implementations and executed automated regression tests, API workflow experiments and cloud workload simulations. Performance decisions were informed by measured results rather than assumptions.
- **Engineering Review:** I used Codex to review the implementation for potential defects, dependency vulnerabilities, concurrency edge cases, redundant code and test-coverage gaps. AI-assisted fixes and additional tests were incorporated into the codebase and validated before redeployment.
- **Deployment and Operations:** I configured Docker Compose, AWS Lightsail, Nginx, HTTPS and application environment settings, managed version control and verified the deployed services. I investigated intermittent LLM failures through direct provider diagnostics and selected Gemini 3.1 Flash-Lite based on observed tool-calling behavior and response times.
- **Technical Documentation:** AI assisted in organizing architectural decisions, setup instructions, operational procedures and verified test results.

## Engineering Ownership and Validation

My contributions included technical decision-making, code integration and adaptation, debugging, functional and performance validation, configuration management and cloud deployment. AI contributed generated implementations, technical recommendations, testing support and review.

The final implementation was evaluated using isolated regression tests, concurrent dispatch scenarios, signed-payment validation, live tracking checks and synthetic workloads. The final AWS workload delivered 300 orders using 100 simulated riders in 54.05 seconds, with zero reported errors and zero recovered transport retries. The recorded evidence and limitations are documented in [TEST_RESULTS.md](TEST_RESULTS.md).

The repository contains both AI-generated code and participant modifications. I am responsible for reviewing the implementation, understanding its engineering decisions and ensuring that the submission complies with the challenge's authorship and AI-use requirements.

## Runtime AI Integration

Gemini 3.1 Flash-Lite is used through an OpenAI-compatible tool-calling interface for customer support. Authorized backend functions retrieve order information and classify delivery delays, while deterministic response composition keeps answers grounded in verified application data.

When the language model is unavailable, an explicitly labeled fallback executes the same trusted backend functions. Critical business operations, including order transitions, dispatch, capacity enforcement and payment verification, remain governed by application logic and database transactions rather than model-generated decisions.
