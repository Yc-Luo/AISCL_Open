import type { StudentImportItem } from '../../../../services/api/course'

export const studentCsvTemplate = '\uFEFF学号,姓名\r\n001001,张三\r\n001002,李四\r\n'

function parseCsvLine(line: string): string[] {
    const cells: string[] = []
    let value = ''
    let quoted = false
    for (let cursor = 0; cursor < line.length; cursor++) {
        const char = line[cursor]
        if (char === '"' && quoted && line[cursor + 1] === '"') {
            value += '"'
            cursor++
        } else if (char === '"') {
            quoted = !quoted
        } else if (char === ',' && !quoted) {
            cells.push(value.trim())
            value = ''
        } else {
            value += char
        }
    }
    if (quoted) throw new Error('CSV 引号未闭合，请检查该行。')
    return [...cells, value.trim()]
}

export function parseStudentCsv(text: string): StudentImportItem[] {
    const lines = text.replace(/^\uFEFF/, '').split(/\r?\n/)
        .map((line, index) => ({ line, number: index + 1 })).filter(item => item.line.trim())
    const header = parseCsvLine(lines[0]?.line || '').map(cell => cell.toLowerCase())
    const numbers = header.filter(cell => ['学号', 'student_number'].includes(cell))
    const names = header.filter(cell => ['姓名', '用户名', 'name', 'username'].includes(cell))
    if (numbers.length !== 1 || names.length !== 1) throw new Error('请使用新模板，保留“学号”和“姓名”两列表头。')
    const numberIndex = header.indexOf(numbers[0])
    const nameIndex = header.indexOf(names[0])
    if (lines.length > 501) throw new Error('每批最多导入 500 名学生，请拆分文件后重试。')
    return lines.slice(1).map(item => {
        const cells = parseCsvLine(item.line)
        const username = cells[nameIndex]
        const student_number = cells[numberIndex]
        if (!username || !student_number) throw new Error(`第 ${item.number} 行缺少学号或姓名。`)
        return { username, student_number }
    })
}
