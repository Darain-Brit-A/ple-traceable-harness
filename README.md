# ple-traceable-harness

An agent harness for the Kaggle hackathon [Agent Harness on Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam) (PLE).

**Status:** early planning. There is no working code yet.

## Goal

Build the system around a language model that lets it solve multi-step engineering tasks in structural, civil, electrical and mechanical engineering.

## Core idea

Every number in a deliverable must trace back to a file in the task folder or to a calculation that ran in code. A non-AI check rejects anything that can't be traced.

## Planned design

1. **Read** the task files and record each input with its source.
2. **Plan** the required deliverables.
3. **Calculate** in Python, with units.
4. **Check** the results and send failures back to the model.
5. **Deliver** the finished files within the time and cost limits.
