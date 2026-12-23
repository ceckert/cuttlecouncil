// Project Go coverage blocks onto statement starts in the original checkout.
// The profile is data only. Never open a filename supplied by the test process.
package main

import (
	"bufio"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"regexp"
	"sort"
	"strconv"
)

type position struct{ line, column int }

func (p position) before(q position) bool {
	return p.line < q.line || (p.line == q.line && p.column < q.column)
}

type block struct {
	start, end position
	hit        bool
}

func number(s string) int {
	n, err := strconv.Atoi(s)
	if err != nil {
		panic(err)
	}
	return n
}

func main() {
	input, err := os.Open(os.Args[1])
	if err != nil {
		panic(err)
	}
	defer input.Close()
	scan := bufio.NewScanner(input)
	if !scan.Scan() || (scan.Text() != "mode: atomic" && scan.Text() != "mode: set") {
		panic("bad profile header")
	}
	row := regexp.MustCompile(`^(.+):([0-9]+)\.([0-9]+),([0-9]+)\.([0-9]+) ([0-9]+) ([0-9]+)$`)
	blocks := map[string][]block{}
	for scan.Scan() {
		m := row.FindStringSubmatch(scan.Text())
		if m == nil {
			panic("invalid profile")
		}
		if number(m[6]) == 0 {
			continue
		}
		blocks[m[1]] = append(blocks[m[1]], block{position{number(m[2]), number(m[3])}, position{number(m[4]), number(m[5])}, number(m[7]) > 0})
	}
	if err := scan.Err(); err != nil {
		panic(err)
	}
	for _, name := range os.Args[3:] {
		ranges := blocks[os.Args[2]+"/"+name]
		if len(ranges) == 0 {
			continue
		}
		set := token.NewFileSet()
		file, err := parser.ParseFile(set, name, nil, parser.SkipObjectResolution)
		if err != nil {
			panic(err)
		}
		hits := map[int]bool{}
		ast.Inspect(file, func(n ast.Node) bool {
			if _, ok := n.(ast.Stmt); !ok {
				return true
			}
			switch n.(type) {
			case *ast.BlockStmt, *ast.EmptyStmt, *ast.CaseClause, *ast.CommClause, *ast.LabeledStmt:
				return true
			}
			// Ignore //line remapping. For nested function literals use the
			// innermost block. A line with mixed hits is not fully covered.
			pos := set.PositionFor(n.Pos(), false)
			p := position{pos.Line, pos.Column}
			var best *block
			for i := range ranges {
				b := &ranges[i]
				if !p.before(b.start) && p.before(b.end) && (best == nil || best.start.before(b.start)) {
					best = b
				}
			}
			if best != nil {
				prev, exists := hits[p.line]
				hits[p.line] = (!exists || prev) && best.hit
			}
			return true
		})
		if len(hits) == 0 {
			continue
		}
		lines := []int{}
		for line := range hits {
			lines = append(lines, line)
		}
		sort.Ints(lines)
		fmt.Println("SF:" + name)
		for _, line := range lines {
			count := 0
			if hits[line] {
				count = 1
			}
			fmt.Printf("DA:%d,%d\n", line, count)
		}
		fmt.Println("end_of_record")
	}
}
