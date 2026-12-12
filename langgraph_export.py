from triage_langgraph import ResolutionAgent

if __name__ == "__main__":
    print(ResolutionAgent().graph.get_graph().draw_mermaid())
