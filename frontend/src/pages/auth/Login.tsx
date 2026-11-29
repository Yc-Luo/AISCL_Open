import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { isAxiosError } from 'axios'
import { ROUTES } from '../../config/routes'
import { useAuthStore } from '../../stores/authStore'
import type { User } from '../../types'

const destinations: Record<User['role'], string> = {
  student: ROUTES.STUDENT.PROJECT_LIST,
  teacher: ROUTES.TEACHER.OVERVIEW,
  admin: ROUTES.MANAGER.DASHBOARD,
}
const field = 'w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-indigo-600 focus:outline-none focus:ring-2 focus:ring-indigo-100'

export default function Login() {
  const [role, setRole] = useState<User['role']>('student')
  const [account, setAccount] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const { login, user } = useAuthStore()
  const navigate = useNavigate()
  const isStudent = role === 'student'

  useEffect(() => {
    if (user) navigate(destinations[user.role], { replace: true })
  }, [user, navigate])

  if (user) return null

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const identifier = account.trim()
    if (isLoading || !identifier) return
    setError('')
    setIsLoading(true)
    try {
      if (role === 'student') await login({ role, student_number: identifier })
      else await login({ role, username: identifier, email: identifier, phone: identifier, password })
    } catch (err) {
      const status = isAxiosError(err) ? err.response?.status : undefined
      if (status === 429) setError('登录尝试过于频繁，请稍后重试。')
      else if (status === 403 && isStudent) setError('本平台未启用学号登录，请联系教师。')
      else if (status === 401 || status === 422) setError(isStudent
        ? '无法以该学号登录，请核对学号并向教师确认已导入班级。'
        : '请核对所选身份、账号和密码。')
      else setError('暂时无法登录，请检查网络后重试。')
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <main className="grid min-h-[100dvh] place-items-center bg-slate-50 px-4 py-6 text-slate-900">
      <section className="w-full max-w-sm rounded-lg border border-slate-200 bg-white p-5 shadow-sm sm:p-7">
        <h1 className="text-xl font-semibold">AISCL 协作学习系统</h1>
        <form className="mt-5" onSubmit={submit}>
          <fieldset disabled={isLoading} className="min-w-0 space-y-4">
            <label className="grid gap-1.5 text-sm font-medium">
              登录身份
              <select className={field} value={role} onChange={event => {
                setRole(event.target.value as User['role'])
                setError('')
                setAccount('')
                setPassword('')
              }}>
                <option value="student">学生</option>
                <option value="teacher">教师</option>
                <option value="admin">管理员</option>
              </select>
            </label>
            <label className="grid gap-1.5 text-sm font-medium">
              {isStudent ? '学号' : '账号'}
              <input
                name={isStudent ? 'student_number' : 'username'}
                type="text"
                value={account}
                className={field}
                maxLength={isStudent ? 80 : 254}
                autoComplete={isStudent ? 'off' : 'username'}
                autoCapitalize="off"
                required
                onChange={event => setAccount(event.target.value)}
                placeholder={isStudent ? '请输入班级名单中的学号' : '用户名、手机号或邮箱'}
              />
            </label>
            {!isStudent && (
              <>
                <label className="grid gap-1.5 text-sm font-medium">
                  密码
                  <input name="password" type="password" required autoComplete="current-password"
                    value={password} onChange={event => setPassword(event.target.value)} className={field} />
                </label>
                <Link to="/forgot-password" className="inline-block text-sm font-medium text-indigo-700 hover:underline">忘记密码？</Link>
              </>
            )}
            {error && <p role="alert" className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</p>}
            <button type="submit" disabled={isLoading || !account.trim() || (!isStudent && !password)}
              className="min-h-10 w-full rounded-md bg-indigo-700 px-3 py-2 text-sm font-semibold text-white hover:bg-indigo-800 disabled:opacity-50">
              {isLoading ? '登录中…' : '登录'}
            </button>
          </fieldset>
        </form>
      </section>
    </main>
  )
}
