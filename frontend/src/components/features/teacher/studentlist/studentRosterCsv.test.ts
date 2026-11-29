import { expect, it } from 'vitest'
import { parseStudentCsv, studentCsvTemplate } from './studentRosterCsv'

it('keeps leading zeros in the CSV template and reads reordered columns', () => {
    expect(parseStudentCsv(studentCsvTemplate)[0]).toEqual({ student_number: '001001', username: '张三' })
    expect(parseStudentCsv('姓名,学号\r\n"王,明","0007a"')).toEqual([{ student_number: '0007a', username: '王,明' }])
})

it('rejects the old password template and reports missing fields without silently skipping rows', () => {
    expect(() => parseStudentCsv('用户名,账号,初始密码\n张三,email@example.org,password')).toThrow('新模板')
    expect(() => parseStudentCsv('学号,姓名\n\n002,')).toThrow('第 3 行')
})
