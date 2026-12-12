#!/bin/zsh
# Ask Claude (headless Claude Code) each question using only the Gencat MCP tools.
# usage: eval/claude_mcp/run.sh [parallelism]   -> results in eval/claude_mcp/out/
set -e
here=${0:A:h}; repo=$(git -C $here rev-parse --show-toplevel)
cd $here; mkdir -p out
cat > mcp.json <<JSON
{"mcpServers":{"gencat":{"command":"$repo/.venv/bin/python","args":["-m","gencat.mcp_server"],"cwd":"$repo","env":{"PYTHONPATH":"$repo"}}}}
JSON
one() {
  claude -p "$2" --model sonnet --mcp-config mcp.json --strict-mcp-config --allowedTools "mcp__gencat" \
    --disallowedTools "Bash,Read,Write,Edit,WebFetch,WebSearch,Glob,Grep,Agent,Task,NotebookEdit" \
    --append-system-prompt "Ets un assistent per a ciutadans de Catalunya. Respon només amb informació obtinguda de les eines MCP gencat. Dona una resposta breu, el pas següent i l'enllaç oficial. Si una cosa no és competència de la Generalitat, digues-ho i indica on anar." \
    --max-turns 15 --output-format stream-json --verbose < /dev/null > out/$1.jsonl 2> out/$1.err
}
i=0; while IFS= read -r q; do
  while (( $(jobs -r | wc -l) >= ${1:-2} )); do sleep 1; done
  one $(printf %02d $i) "$q" &; i=$((i+1))
done < questions.txt; wait
python3 summarize.py > summary.txt && tail -1 summary.txt
