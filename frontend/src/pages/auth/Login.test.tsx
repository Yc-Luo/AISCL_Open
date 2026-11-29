// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { useAuthStore } from '../../stores/authStore'
import type { LoginRequest, User } from '../../types'
import Login from './Login'

vi.mock('../../stores/authStore', async () => {
    const { create } = await import('zustand')
    return { useAuthStore: create<{ user: User | null; login: (request: LoginRequest) => Promise<void> }>(() => ({ user: null, login: vi.fn() })) }
})

function open() {
    render(<MemoryRouter initialEntries={['/login']}><Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/student/projects" element={<h1>学生工作区</h1>} />
        <Route path="/teacher/overview" element={<h1>教师工作台</h1>} />
        <Route path="/manager/dashboard" element={<h1>管理员工作台</h1>} />
    </Routes></MemoryRouter>)
}

beforeEach(() => {
    const login = vi.fn(async (request: LoginRequest) => {
        useAuthStore.setState({ user: { role: request.role } as User })
    })
    useAuthStore.setState({ user: null, login })
})
afterEach(cleanup)

it('uses the student number alone and preserves its leading zeroes', async () => {
    open()
    expect(screen.queryByLabelText('密码')).toBeNull()
    expect(screen.queryByRole('link', { name: '忘记密码？' })).toBeNull()
    fireEvent.change(screen.getByLabelText('学号'), { target: { value: '00072' } })
    fireEvent.click(screen.getByRole('button', { name: '登录' }))
    expect(useAuthStore.getState().login).toHaveBeenCalledWith({ role: 'student', student_number: '00072' })
    await screen.findByRole('heading', { name: '学生工作区' })
})

it.each([['teacher', '教师工作台'], ['admin', '管理员工作台']])('requires password for %s and lands on the right console', async (role, heading) => {
    open()
    fireEvent.change(screen.getByLabelText('登录身份'), { target: { value: role } })
    expect(screen.queryByLabelText('学号')).toBeNull()
    expect((screen.getByLabelText('密码') as HTMLInputElement).required).toBe(true)
    fireEvent.change(screen.getByLabelText('账号'), { target: { value: 'staff-account' } })
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'test-only-password' } })
    fireEvent.click(screen.getByRole('button', { name: '登录' }))
    expect(useAuthStore.getState().login).toHaveBeenCalledWith(expect.objectContaining({ role, password: 'test-only-password' }))
    await screen.findByRole('heading', { name: heading })
})

it('shows the enrollment hint for an unknown student and clears it on switching role', async () => {
    useAuthStore.setState({ login: vi.fn().mockRejectedValue({ isAxiosError: true, response: { status: 401 } }) })
    open()
    fireEvent.change(screen.getByLabelText('学号'), { target: { value: 'does-not-exist' } })
    fireEvent.click(screen.getByRole('button', { name: '登录' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/确认已导入班级/)
    fireEvent.change(screen.getByLabelText('登录身份'), { target: { value: 'teacher' } })
    expect(screen.queryByRole('alert')).toBeNull()
})
